# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the browser build in a real browser, for the tests and the benchmark.

One :class:`WebInstance` is one copy of the game in one Chrome with a profile of its own, which
is what keeps two instances' saves and settings apart (the desktop rig does it with a data
folder per instance). The page is served by :mod:`k2c.webserve` from this machine; the game is
told what the rig tells it through environment variables by ``K2C_*`` query parameters, which
the page honours because it is served from a loopback address. The automation channel is the
same as everywhere else, turned around: the game dials a WebSocket this side listens on
(:meth:`k2c.automation.Client.accept`).

Chrome on an Android device or emulator is the same thing through ``adb``: the browser is
reached through a forwarded DevTools socket, and the device reaches the page, the automation
listener and a local relay through reversed ports, so every address stays ``127.0.0.1``.
"""
from __future__ import annotations

import base64
import json
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from . import automation, cdp, websocket
from .androidsdk import ToolError

REPO_ROOT = Path(__file__).resolve().parents[1]
PROFILES = REPO_ROOT / "work" / "web" / "profiles"
DEFAULT_WINDOW = (1280, 720)
#: Console lines that mean the page or the engine is broken, whatever a test was looking at.
FATAL_MARKERS = ("abort(", "RuntimeError: ", "Uncaught ", "k2c: the data pack could not be mounted")
#: The mod's trace prefix (port/mod/K2C.Mod/Trace.cs); console lines holding it are kept without limit.
TRACE_MARK = "[K2C] "

#: A stand-in for a gamepad, for ``launch(init_scripts=...)``. Chrome has no DevTools command that
#: plugs in a gamepad, so this replaces ``navigator.getGamepads`` before the page's own scripts run:
#: it reports one pad with the standard mapping (17 buttons, 4 axes) once ``window.__k2cPad.connect()``
#: was called, as a pad that is plugged in while the page runs, and announces it with a
#: ``gamepadconnected`` event. The test sets its axes and buttons with ``__k2cPad.set``. It proves
#: the game's side of the gamepad path against a stubbed browser API, not real hardware.
GAMEPAD_STANDIN = r"""
(function () {
  'use strict';
  if (window.__k2cPad) return;
  var BUTTONS = 17, AXES = 4;
  var pad = { connected: false, id: 'Xbox 360 Controller (XInput STANDARD GAMEPAD)', timestamp: 0,
              axes: [], buttons: [], polls: 0, listeners: 0, events: [] };
  function clear() {
    pad.axes = []; pad.buttons = [];
    for (var a = 0; a < AXES; a++) pad.axes.push(0);
    for (var b = 0; b < BUTTONS; b++) pad.buttons.push(0);
  }
  clear();
  function now() { return typeof performance !== 'undefined' ? performance.now() : Date.now(); }
  function snapshot() {
    var buttons = pad.buttons.map(function (value) {
      return Object.freeze({ pressed: value > 0.5, touched: value > 0, value: value });
    });
    return Object.freeze({ id: pad.id, index: 0, connected: pad.connected, mapping: 'standard', timestamp: pad.timestamp,
                           axes: Object.freeze(pad.axes.slice()), buttons: Object.freeze(buttons),
                           vibrationActuator: null, hapticActuators: Object.freeze([]) });
  }
  function getGamepads() {
    pad.polls++;
    return [pad.connected ? snapshot() : null, null, null, null];
  }
  var owner = typeof Navigator !== 'undefined' ? Navigator.prototype : navigator;
  Object.defineProperty(owner, 'getGamepads', { value: getGamepads, configurable: true, writable: true });
  // Count who listens for the pad events (the engine's runtime may or may not).
  var add = window.addEventListener;
  window.addEventListener = function (type) {
    if (type === 'gamepadconnected' || type === 'gamepaddisconnected') pad.listeners++;
    return add.apply(this, arguments);
  };
  function announce(type) {
    var event = new Event(type);
    Object.defineProperty(event, 'gamepad', { value: snapshot() });
    pad.events.push(type);
    window.dispatchEvent(event);
  }
  function report() {
    var pressed = [];
    pad.buttons.forEach(function (value, index) { if (value > 0.5) pressed.push(index); });
    return { connected: pad.connected, id: pad.id, axes: pad.axes.slice(), pressed: pressed, polls: pad.polls,
             listeners: pad.listeners, events: pad.events.slice(), timestamp: pad.timestamp };
  }
  window.__k2cPad = {
    connect: function (id) {
      if (id) pad.id = String(id);
      clear();
      pad.connected = true;
      pad.timestamp = now();
      announce('gamepadconnected');
      return report();
    },
    disconnect: function () {
      if (!pad.connected) return report();
      pad.connected = false;
      pad.timestamp = now();
      announce('gamepaddisconnected');
      return report();
    },
    // axes and buttons: {index: value} (or arrays); values not named keep what they had.
    set: function (axes, buttons) {
      Object.keys(axes || {}).forEach(function (key) {
        var index = Number(key), value = Number(axes[key]);
        if (index >= 0 && index < AXES) pad.axes[index] = Math.max(-1, Math.min(1, value));
      });
      Object.keys(buttons || {}).forEach(function (key) {
        var index = Number(key), raw = buttons[key];
        var value = raw === true ? 1 : raw === false ? 0 : Number(raw);
        if (index >= 0 && index < BUTTONS) pad.buttons[index] = Math.max(0, Math.min(1, value));
      });
      pad.timestamp = now();
      return report();
    },
    release: function () { clear(); pad.timestamp = now(); return report(); },
    state: report,
  };
})();
"""


class WebClient(automation.Client):
    """The automation client of a browser instance. The protocol is the rig's; only some commands
    are given more time, because loading a campaign in a page takes longer than on the desktop
    (the rig's tests call them with the desktop's timeouts)."""

    #: command -> the least time its reply is waited for, in seconds
    SLOW = {"new_game": 600.0, "continue_game": 600.0, "save": 90.0, "join": 600.0, "host": 300.0}

    def request(self, cmd: str, *, timeout: float = 30.0, check: bool = True, **params):
        return super().request(cmd, timeout=max(timeout, self.SLOW.get(cmd, 0.0)), check=check, **params)


def _collect_trace(page: cdp.Page) -> list[str]:
    """Every console line of the mod's trace from now on, in a list without a length limit (the
    page's own console buffer drops old lines; a touch run logs several a second)."""
    lines: list[str] = []

    def listener(event: dict) -> None:
        if event.get("method") != "Runtime.consoleAPICalled":
            return
        entry = cdp.console_entry(event)
        if entry is not None and TRACE_MARK in entry["text"]:
            lines.extend(line for line in entry["text"].splitlines() if TRACE_MARK in line)

    page.add_listener(listener)
    return lines


@dataclass
class WebInstance:
    name: str
    url: str
    browser: cdp.Browser
    page: cdp.Page
    token: str | None = None
    listener: websocket.Server | None = None
    reversed_ports: list[tuple[Path, str | None, int]] = field(default_factory=list)
    _client: automation.Client | None = None
    trace: list[str] = field(default_factory=list)

    # -- the interface the rig's instances have -------------------------------------------
    def running(self) -> bool:
        return not self.page.closed

    def client(self, timeout: float = 180.0) -> automation.Client:
        """The automation client, connected on first use (the game dials in once it has booted).

        A client whose connection has ended (after ``quit``, or a reload of the page) is dropped
        and the next connection the game makes is taken.
        """
        if self._client is not None and self._client.closed:
            self._client = None
        if self._client is None:
            if self.listener is None or self.token is None:
                raise ToolError(f"instance {self.name} was started without automation")
            self._client = WebClient.accept(self.listener, self.token, timeout=timeout, alive=self.running)
        return self._client

    def wait(self, timeout: float | None = None) -> int | None:
        """What the rig's ``wait`` is after ``quit``: in a page the game cannot end the program, it
        closes its automation connection instead (docs/port/automation.md, "In a browser"). Returns 0
        once that connection (or the page) is gone, None when ``timeout`` passed first."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if not self.running() or (self._client is not None and self._client.closed):
                return 0
            if deadline is not None and time.monotonic() >= deadline:
                return None
            time.sleep(0.2)

    def read_log(self) -> str:
        return "\n".join(f"{entry.get('level', 'log')}: {entry.get('text', '')}" for entry in self.page.console())

    def kill(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except OSError:
                pass
            self._client = None
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        for adb, serial, port in self.reversed_ports:
            subprocess.run(_adb(adb, serial, "reverse", "--remove", f"tcp:{port}"), capture_output=True)
        self.reversed_ports = []
        self.browser.close()

    # -- the page -----------------------------------------------------------------------
    def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 30.0):
        return self.page.evaluate(expression, await_promise=await_promise, timeout=timeout)

    def state(self) -> str:
        return self.evaluate("window.k2c ? window.k2c.state : 'no page'")

    def numbers(self) -> dict:
        return self.evaluate("window.k2c.numbers()")

    def wait_state(self, wanted: str, timeout: float = 180.0) -> dict:
        """Wait until the page's loader reports ``wanted``; a failed page raises with its error and log."""
        deadline = time.monotonic() + timeout
        state = None
        while time.monotonic() < deadline:
            if not self.running():
                raise ToolError(f"instance {self.name}: the browser page is gone")
            try:
                state = self.state()
            except cdp.CdpError as error:
                # A page too busy to answer (a slow device, the benchmark's CPU throttle) is still
                # loading: only the deadline ends the wait.
                if "no reply" not in str(error):
                    raise
                continue
            if state == wanted:
                return self.numbers()
            if state == "failed":
                raise ToolError(f"instance {self.name}: the page failed: {self.evaluate('window.k2c.error')}\n"
                                f"{self.read_log()[-4000:]}")
            time.sleep(0.25)
        raise ToolError(f"instance {self.name}: the page is '{state}', not '{wanted}', after {timeout:.0f}s\n"
                        f"{self.read_log()[-4000:]}")

    def fatal_lines(self) -> list[str]:
        """Console lines that mean something broke."""
        return [line for line in self.read_log().splitlines() if any(marker in line for marker in FATAL_MARKERS)]

    def frames(self, seconds: float) -> list[float]:
        """Frame times in milliseconds over ``seconds``, from the browser's frame clock."""
        return self.evaluate(f"window.k2c.frames({float(seconds)})", await_promise=True, timeout=seconds + 30)

    def work(self, seconds: float) -> list[float]:
        """How long each frame callback of the page ran, in milliseconds, over ``seconds``: the
        processor time of a frame, whatever rate the display allows."""
        return self.evaluate(f"window.k2c.work({float(seconds)})", await_promise=True, timeout=seconds + 30)

    def reload(self, timeout: float = 60.0) -> None:
        """Reload the page; the automation client, if any, has to be taken again afterwards."""
        if self._client is not None:
            try:
                self._client.close()
            except OSError:
                pass
            self._client = None
        self.page.reload(timeout=timeout)

    def _drop_client(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except OSError:
                pass
            self._client = None

    def wait_reloaded(self, mark: int, timeout: float = 120.0) -> None:
        """Wait for a reload the page makes by itself (after an import, or the game's "quit"):
        the first load event after ``mark`` (``page.event_mark()`` taken before the action). The
        automation client of the page that went away is dropped."""
        self.page.wait_event("Page.loadEventFired", timeout=timeout, since=mark)
        self._drop_client()

    # -- the mod's trace lines ------------------------------------------------------------
    def trace_lines(self) -> list[str]:
        """The console lines with the mod's ``[K2C]`` prefix since the browser started, in order."""
        return list(self.trace)

    def game_log(self):
        """The trace as ``k2c.touch.GameLog`` reads it from logcat on Android (the Android touch
        driver's steps read the game's reactions from it)."""
        from .touch import GameLog
        return GameLog(self.trace_lines)

    # -- the page's save and storage hooks -------------------------------------------------
    def ask(self, command: str, kind: str, seconds: float = 15.0) -> dict:
        """Sends a page command to the game (``Module.k2cPost``) and returns the data of its first
        answer of ``kind`` (port/web-shell/lib/k2c_bridge.jslib: save -> saved, freeze-saves -> frozen, state -> state)."""
        text = self.evaluate(
            f"window.k2c.ask({json.dumps(command)}, (text) => text.split(' ')[0] === {json.dumps(kind)}, {float(seconds)})",
            await_promise=True, timeout=seconds + 15)
        space = text.find(" ")
        return json.loads(text[space + 1:]) if space >= 0 else {}

    def data_path(self) -> str:
        """The game's ``Application.persistentDataPath`` in the page's file system (``/idbfs/<hash>``)."""
        return self.ask("state", "state")["data_path"]

    def read_files(self, folder: str, depth: int = 6, limit: int = 4 << 20) -> dict[str, bytes]:
        """Every file under ``folder`` of the engine's file system (``Module.k2cFS``) up to ``depth``
        levels and ``limit`` bytes each, as path -> content."""
        found = self.evaluate("""((folder, depth, limit) => {
            const FS = window.k2c && window.k2c.module && window.k2c.module.k2cFS;
            if (!FS) throw new Error('the game is not running');
            const out = {};
            const encode = (bytes) => {
                let text = '';
                for (let at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode.apply(null, bytes.subarray(at, at + 0x8000));
                return btoa(text);
            };
            const walk = (path, level) => {
                let names;
                try { names = FS.readdir(path); } catch (error) { return; }
                for (const name of names) {
                    if (name === '.' || name === '..') continue;
                    const full = path + '/' + name;
                    let folder = false;
                    try { folder = FS.isDir(FS.stat(full).mode); } catch (error) { folder = false; }
                    if (folder) { if (level < depth) walk(full, level + 1); continue; }
                    try {
                        const data = FS.readFile(full);
                        if (data.length <= limit) out[full] = encode(data);
                    } catch (error) { /* not a file */ }
                }
            };
            walk(folder.replace(/\\/+$/, ''), 0);
            return out;
        })(%s, %d, %d)""" % (json.dumps(folder), depth, limit), timeout=60)
        return {path: base64.b64decode(data) for path, data in (found or {}).items()}

    def sync_storage(self, timeout: float = 30.0) -> None:
        """Copies the engine's file system to IndexedDB now (``FS.syncfs``), as the page does before it reloads."""
        self.evaluate("""new Promise((resolve, reject) => {
            const FS = window.k2c && window.k2c.module && window.k2c.module.k2cFS;
            if (!FS) return reject(new Error('the game is not running'));
            FS.syncfs(false, (error) => error ? reject(new Error(String(error))) : resolve(true));
        })""", await_promise=True, timeout=timeout)

    def storage(self) -> dict | None:
        """How far the storing of the game's files in IndexedDB has come: writes ``started`` and
        ``done``, whether one is ``pending``, the last ``error``, the files ``freshened`` (given a
        newer time so that they are stored), the stores ``held`` until the stored files had
        loaded (``Module.k2cStorage``); None before the game runs."""
        return self.numbers().get("storage")

    def wait_stored(self, after: int = 0, timeout: float = 30.0) -> dict:
        """Wait until a write to IndexedDB has finished since write number ``after``
        (``storage()["done"]`` taken before the save) and none is pending: the save is stored."""
        deadline = time.monotonic() + timeout
        state = None
        while time.monotonic() < deadline:
            state = self.storage()
            if state and state["done"] > after and not state["pending"]:
                if state.get("error"):
                    raise ToolError(f"instance {self.name}: storing the files failed: {state['error']}")
                return state
            time.sleep(0.1)
        raise ToolError(f"instance {self.name}: the game's files were not stored within {timeout:.0f}s ({state})")

    def saves_list(self) -> list[dict]:
        """``window.k2c.saves.list()``: name, bytes and sha256 of each save file the page has."""
        return self.evaluate("window.k2c.saves.list()", await_promise=True, timeout=60)

    def saves_export(self) -> tuple[bytes, dict]:
        """``window.k2c.saves.export()``: the ``.k2csave`` archive the page's menu would download,
        and the rest of its answer (files, saved)."""
        result = self.evaluate("window.k2c.saves.export()", await_promise=True, timeout=120)
        return base64.b64decode(result.pop("archive")), result

    def saves_import(self, archive: bytes, timeout: float = 900.0) -> int:
        """``window.k2c.saves.import(archive, true)``: the page checks and installs the archive, then
        reloads; this returns once the reloaded page runs again. The number of files installed."""
        text = base64.b64encode(archive).decode("ascii")
        mark = self.page.event_mark()
        count = self.evaluate(f"window.k2c.saves.import('{text}', true)", await_promise=True, timeout=120)
        self.wait_reloaded(mark, timeout=120)
        self.wait_state("running", timeout=timeout)
        return count

    # -- input ----------------------------------------------------------------------------
    def canvas_geometry(self) -> dict:
        """Where the game's canvas is: ``left``/``top`` and ``css`` size in CSS pixels (what DevTools
        input events use), ``buffer``: its drawing-buffer size (the game's screen pixels)."""
        return self.evaluate("""(() => {
            const canvas = document.getElementById('k2c-canvas');
            const box = canvas.getBoundingClientRect();
            return {left: box.left, top: box.top, css: [box.width, box.height], buffer: [canvas.width, canvas.height],
                    device_pixel_ratio: window.devicePixelRatio};
        })()""")

    def focus_canvas(self) -> str:
        """Gives the canvas the keyboard focus (the page does at start; a test makes sure); returns
        the id of the element that has it."""
        self.page.set_focus_emulation(True)
        return self.evaluate("(() => { const canvas = document.getElementById('k2c-canvas'); canvas.focus();"
                             " return document.activeElement ? document.activeElement.id : ''; })()")

    def element_at(self, x: float, y: float) -> str:
        """The id (or tag) of the topmost element at CSS position (x, y): what a touch there hits."""
        return self.evaluate(f"(() => {{ const e = document.elementFromPoint({float(x)}, {float(y)});"
                             f" return e ? (e.id || e.tagName.toLowerCase()) : ''; }})()")

    def gamepad(self, axes: dict | None = None, buttons: dict | None = None) -> dict:
        """Sets the stand-in pad's axes and buttons (``GAMEPAD_STANDIN``, installed at launch) and
        returns its state; ``{}`` for both just reports it."""
        return self.evaluate(f"window.__k2cPad.set({json.dumps(axes or {})}, {json.dumps(buttons or {})})")

    def gamepad_connect(self, pad_id: str | None = None) -> dict:
        return self.evaluate(f"window.__k2cPad.connect({json.dumps(pad_id)})")

    def gamepad_release(self) -> dict:
        return self.evaluate("window.__k2cPad.release()")


def page_url(site: str, settings: dict[str, str]) -> str:
    return site.rstrip("/") + "/" + ("?" + urlencode(settings) if settings else "")


def _settings(automation_port: int | None, token: str | None, settings: dict[str, str] | None, autostart: bool) -> dict:
    merged = {"K2C_AUTOSTART": "1"} if autostart else {}
    if automation_port:
        merged["K2C_AUTOMATION"] = automation.gate_value(automation_port, token)
    merged.update(settings or {})
    return merged


def launch(site: str, name: str, *, with_automation: bool = True, settings: dict[str, str] | None = None,
           headless: bool = True, window: tuple[int, int] = DEFAULT_WINDOW, mobile: bool = False,
           device_scale_factor: float = 1.0, cpu_throttle: float | None = None, autostart: bool = True,
           software_gl: bool = False, profiles: Path | None = None, extra_args: tuple[str, ...] = (),
           init_scripts: tuple[str, ...] = ()) -> WebInstance:
    """Start Chrome on ``site`` (the URL :func:`k2c.webserve.serve` gave) with a fresh profile.

    ``mobile`` makes the page see a touch device of the window's size (touch events, a mobile
    viewport, ``device_scale_factor``); ``cpu_throttle`` slows the page's main thread by that
    factor. ``settings`` are the game's ``K2C_*`` settings (relay, player name, ...).
    ``init_scripts`` run in the page before its own scripts, on every load (``GAMEPAD_STANDIN``).
    """
    listener = websocket.Server("127.0.0.1", 0) if with_automation else None
    token = secrets.token_hex(16) if with_automation else None
    url = page_url(site, _settings(listener.port if listener else None, token, settings, autostart))
    profile = (profiles or PROFILES) / f"{name}-{secrets.token_hex(4)}"
    browser = None
    try:
        browser = cdp.Browser.launch(profile_dir=profile, headless=headless, window=window, mute=True,
                                     software_gl=software_gl, extra_args=extra_args)
        page = browser.page()
        if mobile:
            # A phone as far as the page can tell: size, pixel ratio, touch, and Chrome for Android's
            # user agent with this Chrome's own version (the page and the engine look at it).
            page.set_viewport(window[0], window[1], device_scale_factor=device_scale_factor, mobile=True)
            page.set_touch_emulation(True)
            version = browser.version().get("Browser", "Chrome/120.0.0.0").split("/")[-1]
            page.call("Emulation.setUserAgentOverride", {
                "userAgent": f"Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                             f"Chrome/{version} Mobile Safari/537.36",
                "platform": "Linux armv81"})
        if cpu_throttle and cpu_throttle > 1:
            page.set_cpu_throttling(cpu_throttle)
        for source in init_scripts:
            page.add_init_script(source)
        trace = _collect_trace(page)
        page.navigate(url, wait="load", timeout=120)
    except BaseException:
        if listener is not None:
            listener.close()
        if browser is not None:
            browser.close()
        raise
    return WebInstance(name, url, browser, page, token, listener, trace=trace)


def _adb(adb: Path, serial: str | None, *arguments: str) -> list[str]:
    return [str(adb), *(["-s", serial] if serial else []), *arguments]


# -- Chrome on an Android device or emulator ---------------------------------------------------
CHROME_PACKAGE = "com.android.chrome"
#: logcat lines that mean a Chrome process on the device was killed or crashed: the low-memory
#: killer's "Kill '<process>'" (lmkd) and its older kernel form, the activity manager killing for
#: memory, Chrome's own notes of a crashed or out-of-memory renderer, a fatal signal. Not counted:
#: the activity manager's plain "has died" and "isolated not needed", which Chrome's normal turnover
#: of renderers (a spare one, one per site) produces all the time.
_CHROME_DEATH = re.compile(r"\bKill '|lowmemorykiller|\blmk\b|low on memory|Fatal signal|renderer.*(crash|oom)|"
                           r"(crash|oom).*renderer|\bOOM\b|out of memory", re.IGNORECASE)


def _adb_text(adb: Path, serial: str | None, *arguments: str, timeout: float = 30.0) -> tuple[int, str]:
    """``adb`` with a time limit: (exit code, stdout and stderr as text); (-1, why) when it did not finish."""
    try:
        done = subprocess.run(_adb(adb, serial, *arguments), capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return -1, str(error)
    return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace").replace("\r\n", "\n")


def android_devices(adb: Path) -> list[str]:
    """Serials of the devices adb lists as ready (``adb devices``, which picks none of them)."""
    code, text = _adb_text(adb, None, "devices", timeout=30)
    if code != 0:
        return []
    return [line.split()[0] for line in text.splitlines()[1:] if line.strip().endswith("device")]


def android_chrome_problem(adb: Path | None, serial: str | None) -> str | None:
    """None when Chrome on the device ``serial`` can run the page, else why not (for a skip):
    no serial, no adb, the device not connected, Chrome not installed or switched off."""
    if not serial:
        return "K2C_DEVICE names no device (set it to the serial of a phone or emulator with Chrome)"
    if adb is None or not Path(adb).is_file():
        return "adb not found (Android SDK platform-tools)"
    devices = android_devices(adb)
    if serial not in devices:
        return f"device {serial} is not connected (connected: {', '.join(devices) or 'none'})"
    code, text = _adb_text(adb, serial, "shell", f"pm list packages {CHROME_PACKAGE}", timeout=60)
    if code != 0:
        return f"could not ask {serial} for its packages: {text.strip()[:200]}"
    if f"package:{CHROME_PACKAGE}\n" not in text + "\n":
        return f"Chrome ({CHROME_PACKAGE}) is not installed on {serial}"
    code, text = _adb_text(adb, serial, "shell", f"pm list packages -d {CHROME_PACKAGE}", timeout=60)
    if f"package:{CHROME_PACKAGE}\n" in text + "\n":
        return f"Chrome ({CHROME_PACKAGE}) is switched off on {serial}"
    return None


#: Chrome's first-run screens (Google's terms of service, sign-in). Until a person has gone through
#: them on the device, Chrome opens no tab and no DevTools socket; a fresh emulator image starts there.
CHROME_FIRST_RUN = "org.chromium.chrome.browser.firstrun."


class ChromeFirstRun(ToolError):
    """Chrome on the device waits on its first-run screens, which a person goes through once."""


def android_chrome_first_run(adb: Path, serial: str | None) -> bool:
    """True when the window in front on the device is one of Chrome's first-run screens."""
    code, text = _adb_text(adb, serial, "shell", "dumpsys window", timeout=60)
    return code == 0 and any(CHROME_FIRST_RUN in line for line in text.splitlines() if "mCurrentFocus" in line)


def android_chrome_version(adb: Path, serial: str | None) -> str | None:
    """The version of Chrome installed on the device (the package manager's ``versionName``)."""
    code, text = _adb_text(adb, serial, "shell", f"dumpsys package {CHROME_PACKAGE}", timeout=60)
    match = re.search(r"versionName=(\S+)", text) if code == 0 else None
    return match.group(1) if match else None


def android_clock(adb: Path, serial: str | None) -> str:
    """The device's clock as logcat's ``-T`` takes it (seconds since the epoch), for ``android_chrome_deaths``."""
    code, text = _adb_text(adb, serial, "shell", "date +%s", timeout=30)
    seconds = text.strip().splitlines()[-1].strip() if code == 0 and text.strip() else ""
    return f"{seconds}.000" if seconds.isdigit() else ""


def android_chrome_deaths(adb: Path, serial: str | None, since: str) -> list[str]:
    """Lines of the device log since ``since`` (``android_clock``) that say a Chrome process died or
    was killed: an out-of-memory kill of the tab shows as its renderer (a sandboxed process) dying."""
    arguments = ["logcat", "-d", "-b", "main,system,crash,events", "-v", "time"] + (["-T", since] if since else [])
    code, text = _adb_text(adb, serial, *arguments, timeout=120)
    if code != 0:
        return [f"(logcat failed: {text.strip()[:200]})"]
    return [line.strip() for line in text.splitlines()
            if ("chrom" in line.lower() or "/cr_" in line) and _CHROME_DEATH.search(line)]


def android_meminfo(adb: Path, serial: str | None) -> str:
    """``dumpsys meminfo --package com.android.chrome``: memory of every Chrome process, as text."""
    return _adb_text(adb, serial, "shell", f"dumpsys meminfo --package {CHROME_PACKAGE}", timeout=120)[1]


def _viewport(instance: WebInstance) -> dict:
    return instance.evaluate("({width: innerWidth, height: innerHeight, fullscreen: !!document.fullscreenElement,"
                             " orientation: screen.orientation ? screen.orientation.type : null})")


def _element_centre(instance: WebInstance, element_id: str):
    """CSS centre of a visible page element, or None."""
    return instance.evaluate(f"""(() => {{
        const e = document.getElementById({json.dumps(element_id)});
        if (!e || e.hidden) return null;
        const box = e.getBoundingClientRect();
        if (!box.width || !box.height) return null;
        return [box.left + box.width / 2, box.top + box.height / 2];
    }})()""")


def landscape_by_touch(instance: WebInstance, timeout: float = 15.0) -> dict:
    """Puts a page on a phone held upright into landscape the way a player does: a tap on the
    page's menu button, a tap on "Full screen" (the page then asks the browser for landscape).
    Touch events through DevTools, on a page that runs. Returns what happened: the viewport
    ``before`` and ``after``, the ``taps``, an ``error`` if landscape did not come."""
    before = _viewport(instance)
    done: dict = {"before": before, "taps": []}
    if before["width"] > before["height"]:
        done["after"] = before
        return done
    for element_id in ("k2c-menu-button", "k2c-fullscreen"):
        deadline = time.monotonic() + 10
        centre = _element_centre(instance, element_id)
        while centre is None and time.monotonic() < deadline:
            time.sleep(0.25)
            centre = _element_centre(instance, element_id)
        if centre is None:
            done["error"] = f"#{element_id} is not shown"
            done["after"] = _viewport(instance)
            return done
        instance.page.tap(*centre, hold=0.08)
        done["taps"].append({element_id: [round(value) for value in centre]})
        time.sleep(1.0)
    deadline = time.monotonic() + timeout
    after = _viewport(instance)
    while after["width"] <= after["height"] and time.monotonic() < deadline:
        time.sleep(0.25)
        after = _viewport(instance)
    if after["width"] <= after["height"]:
        done["error"] = f"still upright {timeout:.0f} s after the taps"
    time.sleep(2.0)                     # the engine resizes its canvas on the next frames
    done["after"] = _viewport(instance)
    return done


@dataclass
class AndroidWebInstance(WebInstance):
    """A page in Chrome on a device. Ending it closes its own tab (a test runs many; other tabs
    on the device stay as they are) and removes the port forwards."""

    adb: Path | None = None
    serial: str | None = None

    def kill(self) -> None:
        if not self.page.closed:
            try:
                self.page.close()
            except (OSError, cdp.CdpError):
                pass
        super().kill()


def launch_android(site_port: int, name: str, adb: Path, serial: str | None = None, *, with_automation: bool = True,
                   settings: dict[str, str] | None = None, extra_ports: tuple[int, ...] = (),
                   autostart: bool = True, timeout: float = 180.0) -> AndroidWebInstance:
    """Open the page in Chrome on an Android device or emulator.

    The device reaches this machine's page server, automation listener and any ``extra_ports``
    (a local relay) through ``adb reverse``, so the page is on ``127.0.0.1`` there too and takes
    its settings from the query. Chrome is brought to the front (a page in a tab that is not shown
    gets no frames) and the page opens in a tab of its own, which ``kill`` closes again. Chrome's
    own data on the device is not cleared: the page's saves are whatever earlier runs left, as on
    a real phone.
    """
    listener = websocket.Server("127.0.0.1", 0) if with_automation else None
    token = secrets.token_hex(16) if with_automation else None
    ports = [site_port, *extra_ports] + ([listener.port] if listener else [])
    reversed_ports = []
    browser = None
    try:
        for port in ports:
            code, text = _adb_text(adb, serial, "reverse", f"tcp:{port}", f"tcp:{port}")
            if code != 0:
                raise ToolError(f"adb reverse tcp:{port} failed: {text.strip()}")
            reversed_ports.append((adb, serial, port))
        url = page_url(f"http://127.0.0.1:{site_port}",
                       _settings(listener.port if listener else None, token, settings, autostart))
        _adb_text(adb, serial, "shell", "input keyevent KEYCODE_WAKEUP")
        cdp.Browser.start_android_chrome(serial, adb, None)
        try:
            browser = cdp.Browser.attach_android(serial, adb, timeout=60)
        except ToolError as error:
            if android_chrome_first_run(adb, serial):
                raise ChromeFirstRun(f"Chrome on {serial or 'the device'} shows its first-run screens (Google's terms "
                                     f"of service): open Chrome there once, go through them, then run again") from error
            raise
        page = browser.new_page("about:blank")
        try:
            page.bring_to_front()
        except cdp.CdpError:
            pass
        trace = _collect_trace(page)
        page.navigate(url, wait="load", timeout=timeout)
    except BaseException:
        if listener is not None:
            listener.close()
        if browser is not None:
            for page_open in list(browser._pages):
                try:
                    page_open.close()
                except (OSError, cdp.CdpError):
                    pass
            browser.close()
        for entry in reversed_ports:
            subprocess.run(_adb(entry[0], entry[1], "reverse", "--remove", f"tcp:{entry[2]}"), capture_output=True)
        raise
    return AndroidWebInstance(name, url, browser, page, token, listener, reversed_ports, trace=trace, adb=adb,
                              serial=serial)
