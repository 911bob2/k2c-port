# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drive Chrome over the Chrome DevTools Protocol (CDP), on the standard library.

Why: the browser build of the game is tested in a real Chrome, on the desktop and on an
Android device, and the project adds no third-party packages (docs/decisions.md, D5). CDP is
JSON over a WebSocket (``k2c.websocket``), with page discovery over plain HTTP:

    browser = Browser.launch(profile_dir=Path("work/chrome-a"), headless=True)
    page = browser.page()
    page.navigate("http://127.0.0.1:8000/")
    print(page.evaluate("navigator.userAgent"))
    png = page.screenshot()
    browser.close()

    phone = Browser.attach_android(None, adb)       # Chrome already running on the device
    page = phone.new_page("http://10.0.2.2:8000/")

Each ``Browser.launch`` gets its own ``--user-data-dir``: separate profiles are how two test
instances run side by side without sharing state, and current Chrome refuses
``--remote-debugging-port`` on the default profile anyway. The DevTools port is picked by
Chrome (``--remote-debugging-port=0``) and read from ``DevToolsActivePort`` in the profile.

Windows that are minimized, off-screen or covered can make Chrome throttle timers and stop
producing frames; a test window can end up in any of those states, so the launch flags switch off
background timer throttling, renderer backgrounding and occlusion backgrounding. Headless runs
(``--headless=new``) keep the hardware GPU through ANGLE (``--use-angle=d3d11`` on Windows);
``software_gl`` switches to SwiftShader instead.

Connections send no ``Origin`` header, which Chrome's DevTools server accepts without
``--remote-allow-origins`` (that switch is only needed for clients that send an Origin, such as
pages); ``remote_allow_origins`` passes it when wanted.
"""
from __future__ import annotations

import base64
import collections
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

from k2c import websocket
from k2c.androidsdk import ToolError

LAUNCH_FLAGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-default-apps",
    "--disable-extensions",
    "--disable-sync",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-hang-monitor",
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--hide-crash-restore-bubble",
    "--noerrdialogs",
    "--password-store=basic",
    "--use-mock-keychain",
)
HARDWARE_GL_FLAGS = ("--ignore-gpu-blocklist", "--enable-gpu")
SOFTWARE_GL_FLAGS = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")
EVENT_BUFFER = 20000
CONSOLE_BUFFER = 5000

# key name -> (key, code, windows virtual key code, text, location)
KEYS: dict[str, tuple[str, str, int, str, int]] = {
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, "", 0),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, "", 0),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, "", 0),
    "ArrowDown": ("ArrowDown", "ArrowDown", 40, "", 0),
    "Space": (" ", "Space", 32, " ", 0),
    "Enter": ("Enter", "Enter", 13, "\r", 0),
    "Escape": ("Escape", "Escape", 27, "", 0),
    "Tab": ("Tab", "Tab", 9, "", 0),
    "Backspace": ("Backspace", "Backspace", 8, "", 0),
    "Shift": ("Shift", "ShiftLeft", 16, "", 1),
    "ShiftRight": ("Shift", "ShiftRight", 16, "", 2),
    "Control": ("Control", "ControlLeft", 17, "", 1),
    "Alt": ("Alt", "AltLeft", 18, "", 1),
}
KEYS.update({c: (c, f"Key{c.upper()}", ord(c.upper()), c, 0) for c in "abcdefghijklmnopqrstuvwxyz"})
KEYS.update({d: (d, f"Digit{d}", ord(d), d, 0) for d in "0123456789"})
KEYS.update({f"F{n}": (f"F{n}", f"F{n}", 111 + n, "", 0) for n in range(1, 13)})
_KEY_ALIASES = {"left": "ArrowLeft", "right": "ArrowRight", "up": "ArrowUp", "down": "ArrowDown", " ": "Space",
                "space": "Space", "enter": "Enter", "return": "Enter", "esc": "Escape", "escape": "Escape",
                "shift": "Shift", "tab": "Tab", "backspace": "Backspace", "ctrl": "Control", "control": "Control",
                "alt": "Alt", "shiftleft": "Shift", "shiftright": "ShiftRight"}
_MODIFIER_BITS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}


class CdpError(RuntimeError):
    """A DevTools command failed (the protocol's ``error`` reply) or the connection ended."""

    def __init__(self, message: str, *, code: int | None = None, method: str | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.method = method
        self.data = data


class JavaScriptError(RuntimeError):
    """A script run with ``Page.evaluate`` threw; ``text`` is the exception as the console shows it."""

    def __init__(self, text: str, details: dict):
        super().__init__(text)
        self.text = text
        self.details = details


def find_chrome() -> Path:
    """Chrome's executable: ``K2C_CHROME``, then Google Chrome, Chromium and Microsoft Edge in their usual places."""
    explicit = os.environ.get("K2C_CHROME")
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return path
        raise ToolError(f"K2C_CHROME points to {explicit}, which is not a file")
    candidates: list[Path] = []
    if sys.platform == "win32":
        roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        roots = [Path(root) for root in roots if root]
        roots += [Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)")]
        for relative in (r"Google\Chrome\Application\chrome.exe", r"Chromium\Application\chrome.exe",
                         r"Microsoft\Edge\Application\msedge.exe"):
            candidates += [root / relative for root in roots]
    elif sys.platform == "darwin":
        for app in ("Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
                    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
            candidates += [Path("/Applications") / app, Path.home() / "Applications" / app]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                     "microsoft-edge-stable"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
        candidates += [Path("/opt/google/chrome/chrome"), Path("/snap/bin/chromium")]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ToolError("no Chrome, Chromium or Edge found; install Google Chrome or set K2C_CHROME to its executable")


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(url: str, *, method: str = "GET", timeout: float = 10.0) -> Any:
    request = urllib.request.Request(url, method=method)
    with _NO_PROXY.open(request, timeout=timeout) as response:
        body = response.read()
    return json.loads(body) if body.strip() else None


class Browser:
    """One Chrome: a child process this object started, or Chrome on a device reached through adb."""

    def __init__(self, port: int, *, process: subprocess.Popen | None = None, profile_dir: Path | None = None,
                 adb: Path | None = None, serial: str | None = None, log_path: Path | None = None):
        self.port = port
        self.process = process
        self.profile_dir = profile_dir
        self.adb = adb
        self.serial = serial
        self.log_path = log_path
        self._log_handle = None
        self.args: list[str] = []
        self._pages: list[Page] = []
        self._closed = False

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # ---- starting --------------------------------------------------------------------------

    @classmethod
    def launch(cls, *, profile_dir: Path, headless: bool = False, window: tuple[int, int] = (1280, 720),
               window_position: tuple[int, int] | None = None, mute: bool = True, software_gl: bool = False,
               extra_args: Iterable[str] = (), url: str = "about:blank", chrome: Path | None = None,
               remote_allow_origins: str | None = None, timeout: float = 30.0) -> "Browser":
        """Starts Chrome with a fresh profile in ``profile_dir`` (created) and DevTools on a free port.

        ``window_position`` places a visible window (e.g. on a second screen, or partly off-screen
        so it does not cover other windows); ``headless`` runs without a window.
        """
        executable = Path(chrome) if chrome else find_chrome()
        profile_dir = Path(profile_dir).resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        port_file = profile_dir / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        args = [str(executable), f"--user-data-dir={profile_dir}", "--remote-debugging-port=0", *LAUNCH_FLAGS,
                f"--window-size={window[0]},{window[1]}"]
        if window_position is not None:
            args.append(f"--window-position={window_position[0]},{window_position[1]}")
        if mute:
            args.append("--mute-audio")
        if headless:
            args.append("--headless=new")
        if software_gl:
            args += SOFTWARE_GL_FLAGS
        else:
            args += HARDWARE_GL_FLAGS
            if headless and sys.platform == "win32":
                args.append("--use-angle=d3d11")
            elif headless and sys.platform == "darwin":
                args.append("--use-angle=metal")
        if remote_allow_origins:
            args.append(f"--remote-allow-origins={remote_allow_origins}")
        args += list(extra_args)
        args.append(url)
        log_path = profile_dir / "chrome-stderr.log"
        log_handle = log_path.open("wb")
        try:
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log_handle)
        except OSError as error:
            log_handle.close()
            raise ToolError(f"could not start {executable}: {error}") from error
        browser = cls(0, process=process, profile_dir=profile_dir, log_path=log_path)
        browser._log_handle = log_handle
        browser.args = args
        try:
            browser.port = browser._wait_port_file(port_file, timeout)
            browser._wait_http(timeout)
        except BaseException:
            browser.close(delete_profile=False)
            raise
        return browser

    def _wait_port_file(self, port_file: Path, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                raise ToolError(f"Chrome exited with code {self.process.returncode} before DevTools came up"
                                + self._log_tail())
            try:
                first = port_file.read_text(encoding="utf-8").splitlines()[0].strip()
                if first.isdigit():
                    return int(first)
            except (OSError, IndexError):
                pass
            time.sleep(0.05)
        raise ToolError(f"Chrome did not write {port_file} within {timeout:.0f}s" + self._log_tail())

    def _wait_http(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                self.version()
                return
            except (OSError, ValueError) as error:
                last = error
                time.sleep(0.1)
        raise ToolError(f"Chrome's DevTools endpoint {self.endpoint} did not answer: {last}")

    def _log_tail(self) -> str:
        if self.log_path is None:
            return ""
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        except OSError:
            return ""
        return ("\n" + "\n".join(lines)) if lines else ""

    @classmethod
    def attach_android(cls, serial: str | None, adb: Path, *, socket_name: str = "chrome_devtools_remote",
                       timeout: float = 15.0) -> "Browser":
        """Reaches Chrome on a device or emulator through ``adb forward tcp:0 localabstract:<socket>``.

        Chrome must be running on the device (``start_android_chrome`` starts it); its DevTools
        socket exists while it runs. Other Chromium builds use other socket names (for example
        ``chrome_devtools_remote`` for Chrome, ``webview_devtools_remote_<pid>`` for WebViews).
        """
        base = [str(adb)] + (["-s", serial] if serial else [])
        try:
            done = subprocess.run(base + ["forward", "tcp:0", f"localabstract:{socket_name}"], capture_output=True,
                                  text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ToolError(f"adb forward failed: {error}") from error
        port_text = done.stdout.strip()
        if done.returncode != 0 or not port_text.isdigit():
            raise ToolError(f"adb forward failed: {(done.stderr or done.stdout).strip()}")
        browser = cls(int(port_text), adb=Path(adb), serial=serial)
        try:
            browser._wait_http(timeout)
        except BaseException:
            browser.close()
            raise
        return browser

    @staticmethod
    def start_android_chrome(serial: str | None, adb: Path, url: str | None = "about:blank", *,
                             package: str = "com.android.chrome",
                             activity: str = "com.google.android.apps.chrome.Main") -> None:
        """Brings Chrome on the device to the front (``am start``), which also brings up its DevTools
        socket. With ``url`` it opens that address in a tab (a new one, as any link from another app
        does); with None it only starts Chrome or brings it forward with the tabs it has.

        The device's shell gets the command as one line, so the address is quoted for it (a ``&``
        of a query would otherwise end the command there).
        """
        base = [str(adb)] + (["-s", serial] if serial else [])
        command = f"am start -n {package}/{activity}"
        if url is not None:
            command += " -a android.intent.action.VIEW -d '" + url.replace("'", "'\\''") + "'"
        try:
            done = subprocess.run(base + ["shell", command], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ToolError(f"could not start {package} on the device: {error}") from error
        if done.returncode != 0 or "Error" in done.stdout:
            raise ToolError(f"could not start {package} on the device: {(done.stdout + done.stderr).strip()}")

    # ---- targets ---------------------------------------------------------------------------

    def version(self) -> dict:
        """``/json/version``: Browser, Protocol-Version, User-Agent, webSocketDebuggerUrl."""
        return _http_json(f"{self.endpoint}/json/version")

    def targets(self) -> list[dict]:
        """``/json/list``: every target (pages, iframes, workers)."""
        return _http_json(f"{self.endpoint}/json/list")

    def page_targets(self) -> list[dict]:
        return [target for target in self.targets() if target.get("type") == "page"]

    def _ws_url(self, target: dict) -> str:
        """The target's WebSocket URL, pointed at this endpoint (adb forwards report the device's own host)."""
        url = target.get("webSocketDebuggerUrl")
        if not url:
            raise CdpError(f"target {target.get('id')} has no webSocketDebuggerUrl (another client attached?)")
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit(("ws", f"127.0.0.1:{self.port}", parts.path, parts.query, ""))

    def attach(self, target: dict) -> "Page":
        page = Page(self._ws_url(target), target_id=target.get("id"), browser=self)
        self._pages.append(page)
        return page

    def page(self, *, timeout: float = 10.0) -> "Page":
        """Attaches to the first page target (the tab Chrome opened at launch)."""
        deadline = time.monotonic() + timeout
        while True:
            pages = self.page_targets()
            if pages:
                return self.attach(pages[0])
            if time.monotonic() >= deadline:
                raise CdpError("Chrome has no page target")
            time.sleep(0.1)

    def new_page(self, url: str = "about:blank") -> "Page":
        """Opens a tab (``/json/new``; current Chrome wants ``PUT`` there, older versions ``GET``)."""
        address = f"{self.endpoint}/json/new?{urllib.parse.quote(url, safe=':/?&=#%')}"
        try:
            target = _http_json(address, method="PUT")
        except urllib.error.HTTPError as error:
            if error.code not in (400, 405):
                raise
            target = _http_json(address, method="GET")
        return self.attach(target)

    def close_target(self, target_id: str) -> None:
        try:
            _NO_PROXY.open(urllib.request.Request(f"{self.endpoint}/json/close/{target_id}"), timeout=5).read()
        except (OSError, ValueError):
            pass

    # ---- ending ----------------------------------------------------------------------------

    def close(self, delete_profile: bool = True, *, timeout: float = 10.0) -> None:
        """Ends this browser: closes page connections, stops the child Chrome (or removes the adb
        forward) and, for a launched Chrome, deletes the profile directory when ``delete_profile``."""
        if self._closed:
            return
        self._closed = True
        for page in self._pages:
            page.detach()
        if self.process is not None:
            self._stop_process(timeout)
        if self._log_handle is not None:
            self._log_handle.close()
        if self.adb is not None:
            base = [str(self.adb)] + (["-s", self.serial] if self.serial else [])
            try:
                subprocess.run(base + ["forward", "--remove", f"tcp:{self.port}"], capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if delete_profile and self.process is not None and self.profile_dir is not None:
            for attempt in range(20):
                try:
                    shutil.rmtree(self.profile_dir)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.25)

    def _stop_process(self, timeout: float) -> None:
        process = self.process
        if process.poll() is None and self.port:
            try:
                ws_url = self.version().get("webSocketDebuggerUrl")
                if ws_url:
                    with websocket.connect(ws_url, timeout=5) as conn:
                        conn.send_text(json.dumps({"id": 1, "method": "Browser.close"}))
                        conn.recv(timeout=2)
            except (OSError, ValueError, websocket.WebSocketError):
                pass
            try:
                process.wait(timeout)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=30)
            else:
                process.kill()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                pass

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Page:
    """One page target. ``call`` sends a CDP command; a reader thread files replies and events.

    Events are kept in order (up to ``EVENT_BUFFER``, oldest dropped) with increasing indices;
    ``event_mark()`` gives the index the next event will get, so a wait can ignore what came
    before an action. Page, Runtime and Log events are enabled on attach.
    """

    def __init__(self, ws_url: str, *, target_id: str | None = None, browser: Browser | None = None,
                 enable: bool = True, timeout: float = 10.0):
        self.ws_url = ws_url
        self.target_id = target_id
        self.browser = browser
        self._conn = websocket.connect(ws_url, timeout=timeout, max_message_size=512 * 1024 * 1024)
        self._lock = threading.Condition()
        self._next_id = 0
        self._replies: dict[int, dict] = {}
        self._events: collections.deque[dict] = collections.deque()
        self._event_base = 0
        self._console: collections.deque[dict] = collections.deque(maxlen=CONSOLE_BUFFER)
        self._listeners: list[Callable[[dict], None]] = []
        self._closed: str | None = None
        self._performance = False
        self._reader = threading.Thread(target=self._read_loop, name="k2c-cdp-reader", daemon=True)
        self._reader.start()
        if enable:
            for domain in ("Page", "Runtime", "Log"):
                self.call(f"{domain}.enable")
            self.call("Page.setLifecycleEventsEnabled", {"enabled": True})

    # ---- protocol --------------------------------------------------------------------------

    def _read_loop(self) -> None:
        reason = "connection closed"
        try:
            while True:
                kind, data = self._conn.recv()
                try:
                    message = json.loads(data)
                except (ValueError, TypeError):
                    continue
                self._dispatch(message)
        except websocket.ConnectionClosed as closed:
            reason = f"DevTools connection closed ({closed.code}{': ' + closed.reason if closed.reason else ''})"
        except OSError as error:
            reason = f"DevTools connection failed: {error}"
        with self._lock:
            self._closed = reason
            self._lock.notify_all()

    def _dispatch(self, message: dict) -> None:
        with self._lock:
            if "id" in message:
                self._replies[message["id"]] = message
            elif "method" in message:
                message["_received"] = time.monotonic()
                self._events.append(message)
                if len(self._events) > EVENT_BUFFER:
                    self._events.popleft()
                    self._event_base += 1
                entry = _console_entry(message)
                if entry is not None:
                    self._console.append(entry)
            self._lock.notify_all()
            listeners = list(self._listeners)
        if "method" in message:
            for listener in listeners:
                try:
                    listener(message)
                except Exception:
                    pass

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0,
             session_id: str | None = None) -> dict:
        """Sends one command and returns its ``result``; raises ``CdpError`` on an error reply."""
        with self._lock:
            if self._closed:
                raise CdpError(f"{method}: {self._closed}", method=method)
            self._next_id += 1
            call_id = self._next_id
        message: dict[str, Any] = {"id": call_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        try:
            self._conn.send_text(json.dumps(message, separators=(",", ":")))
        except OSError as error:
            raise CdpError(f"{method}: send failed: {error}", method=method) from error
        deadline = time.monotonic() + timeout
        with self._lock:
            while call_id not in self._replies:
                if self._closed:
                    raise CdpError(f"{method}: {self._closed}", method=method)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CdpError(f"{method}: no reply within {timeout:.0f}s", method=method)
                self._lock.wait(remaining)
            reply = self._replies.pop(call_id)
        if "error" in reply:
            error = reply["error"]
            raise CdpError(f"{method}: {error.get('message')} ({error.get('code')})"
                           + (f": {error['data']}" if error.get("data") else ""),
                           code=error.get("code"), method=method, data=error.get("data"))
        return reply.get("result", {})

    def event_mark(self) -> int:
        """Index the next event will get; pass it as ``since`` to wait only for later events."""
        with self._lock:
            return self._event_base + len(self._events)

    def events(self, name: str | None = None, since: int = 0) -> list[dict]:
        with self._lock:
            start = max(0, since - self._event_base)
            return [e for e in itertools.islice(self._events, start, None) if name is None or e.get("method") == name]

    def wait_event(self, name: str, predicate: Callable[[dict], bool] | None = None, *, timeout: float = 30.0,
                   since: int = 0) -> dict:
        """First event ``name`` (at index ``since`` or later) whose ``params`` satisfy ``predicate``."""
        deadline = time.monotonic() + timeout
        checked = since
        with self._lock:
            while True:
                start = max(0, checked - self._event_base)
                for event in itertools.islice(self._events, start, None):
                    if event.get("method") == name and (predicate is None or predicate(event.get("params", {}))):
                        return event
                checked = self._event_base + len(self._events)
                if self._closed:
                    raise CdpError(f"{self._closed} while waiting for {name}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CdpError(f"no {name} event within {timeout:.0f}s")
                self._lock.wait(remaining)

    def add_listener(self, callback: Callable[[dict], None]) -> None:
        """Calls ``callback(event)`` on the reader thread for every event (keep it short)."""
        with self._lock:
            self._listeners.append(callback)

    @property
    def closed(self) -> bool:
        return self._closed is not None

    # ---- page helpers ----------------------------------------------------------------------

    def navigate(self, url: str, wait: str = "load", timeout: float = 60.0) -> dict:
        """Navigates and waits for ``load``, ``domcontentloaded`` or nothing (``none``).

        The wait matches the lifecycle event of this navigation's own loader, so a load event
        left over from an earlier page does not end it. Same-document navigations (a new
        ``#hash``) have no loader and return at once.
        """
        mark = self.event_mark()
        result = self.call("Page.navigate", {"url": url}, timeout=timeout)
        if result.get("errorText"):
            raise CdpError(f"navigation to {url} failed: {result['errorText']}", method="Page.navigate")
        loader = result.get("loaderId")
        if wait == "none" or not loader:
            return result
        name = {"load": "load", "domcontentloaded": "DOMContentLoaded"}[wait]
        self.wait_event("Page.lifecycleEvent", lambda p: p.get("loaderId") == loader and p.get("name") == name,
                        timeout=timeout, since=mark)
        return result

    def reload(self, wait: str = "load", timeout: float = 60.0, ignore_cache: bool = False) -> None:
        mark = self.event_mark()
        self.call("Page.reload", {"ignoreCache": ignore_cache}, timeout=timeout)
        if wait != "none":
            event = {"load": "Page.loadEventFired", "domcontentloaded": "Page.domContentEventFired"}[wait]
            self.wait_event(event, timeout=timeout, since=mark)

    def evaluate(self, expression: str, await_promise: bool = False, timeout: float = 30.0) -> Any:
        """Runs ``expression`` in the page and returns its value as JSON (undefined: None).

        Raises ``JavaScriptError`` with the exception text when the script (or the awaited
        promise) throws.
        """
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                                "awaitPromise": await_promise, "userGesture": True},
                           timeout=timeout)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            exception = details.get("exception", {})
            text = exception.get("description") or exception.get("value") or details.get("text", "exception")
            raise JavaScriptError(str(text), details)
        return _remote_value(result.get("result", {}))

    def console(self, since: float | None = None) -> list[dict]:
        """Collected console output: dicts with ``source`` (console, exception, log), ``level``,
        ``text``, ``timestamp`` (ms since the epoch) and ``url`` when known."""
        with self._lock:
            entries = list(self._console)
        return entries if since is None else [entry for entry in entries if entry["timestamp"] >= since]

    def clear_console(self) -> None:
        with self._lock:
            self._console.clear()

    def screenshot(self, *, format: str = "png", quality: int | None = None, timeout: float = 30.0) -> bytes:
        params: dict[str, Any] = {"format": format}
        if quality is not None:
            params["quality"] = quality
        return base64.b64decode(self.call("Page.captureScreenshot", params, timeout=timeout)["data"])

    def set_viewport(self, width: int, height: int, device_scale_factor: float = 1, mobile: bool = False) -> None:
        self.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                                                         "deviceScaleFactor": device_scale_factor, "mobile": mobile})

    def clear_viewport(self) -> None:
        self.call("Emulation.clearDeviceMetricsOverride")

    def set_touch_emulation(self, enabled: bool, max_touch_points: int = 5) -> None:
        params: dict[str, Any] = {"enabled": enabled}
        if enabled:
            params["maxTouchPoints"] = max_touch_points
        self.call("Emulation.setTouchEmulationEnabled", params)

    def set_cpu_throttling(self, rate: float) -> None:
        """Slows the page's CPU by ``rate`` (1 is no throttling)."""
        self.call("Emulation.setCPUThrottlingRate", {"rate": rate})

    def touch(self, kind: str, points: Iterable[tuple[float, float] | dict] = ()) -> None:
        """``Input.dispatchTouchEvent``; ``kind`` is start, move, end or cancel; points are (x, y) or dicts."""
        kinds = {"start": "touchStart", "move": "touchMove", "end": "touchEnd", "cancel": "touchCancel"}
        touch_points = []
        for index, point in enumerate(points):
            if isinstance(point, dict):
                touch_points.append({"id": index, **point})
            else:
                touch_points.append({"x": point[0], "y": point[1], "id": index})
        self.call("Input.dispatchTouchEvent", {"type": kinds.get(kind, kind), "touchPoints": touch_points})

    def tap(self, x: float, y: float, hold: float = 0.05) -> None:
        self.touch("start", [(x, y)])
        time.sleep(hold)
        self.touch("end", [])

    def drag(self, x0: float, y0: float, x1: float, y1: float, duration: float = 0.3, steps: int | None = None,
             hold: float = 0.0) -> None:
        """One finger from (x0, y0) to (x1, y1) over ``duration`` seconds, then kept still there for
        ``hold`` seconds before it is lifted (a held drag: walking with the game's touch controls)."""
        steps = steps or max(2, int(duration * 60))
        self.touch("start", [(x0, y0)])
        for step in range(1, steps + 1):
            time.sleep(duration / steps)
            t = step / steps
            self.touch("move", [(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)])
        if hold > 0:
            time.sleep(hold)
        self.touch("end", [])

    def key(self, key: str, code: str | None = None, kind: str = "down", *, windows_virtual_key_code: int | None = None,
            text: str | None = None, modifiers: int = 0) -> None:
        """``Input.dispatchKeyEvent`` for one key going down or up. ``key`` may be a name from
        ``KEYS`` (``ArrowLeft``, ``a``, ``Space``, ``Enter``, ``Escape``, ``Shift``, ``1``...) or
        an alias (``left``, ``space``, ``esc``); ``code`` and the rest are then filled in."""
        info = _key_info(key)
        if info is not None:
            key_value, default_code, vk, default_text, location = info
        else:
            key_value, default_code, vk, default_text, location = key, key, 0, "", 0
        code = code or default_code
        vk = windows_virtual_key_code if windows_virtual_key_code is not None else vk
        text = default_text if text is None else text
        params: dict[str, Any] = {"key": key_value, "code": code, "windowsVirtualKeyCode": vk,
                                  "nativeVirtualKeyCode": vk, "modifiers": modifiers}
        if location:
            params["location"] = location
        if kind == "down":
            params["type"] = "keyDown" if text else "rawKeyDown"
            if text:
                params["text"] = text
                params["unmodifiedText"] = text
        elif kind == "up":
            params["type"] = "keyUp"
        else:
            raise ValueError(f"kind must be 'down' or 'up', not {kind!r}")
        self.call("Input.dispatchKeyEvent", params)

    def press(self, key: str, hold: float = 0.05, **kwargs) -> None:
        """Key down, ``hold`` seconds, key up."""
        self.key(key, kind="down", **kwargs)
        time.sleep(hold)
        self.key(key, kind="up", **{k: v for k, v in kwargs.items() if k != "text"})

    def mouse_click(self, x: float, y: float, button: str = "left", click_count: int = 1) -> None:
        self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                   "clickCount": click_count})

    def metrics(self) -> dict[str, float]:
        """``Performance.getMetrics`` as name -> value (JSHeapUsedSize, Nodes, TaskDuration, ...)."""
        if not self._performance:
            self.call("Performance.enable")
            self._performance = True
        return {item["name"]: item["value"] for item in self.call("Performance.getMetrics")["metrics"]}

    def heap_usage(self) -> dict:
        """``Runtime.getHeapUsage``: usedSize and totalSize of the JavaScript heap, in bytes."""
        return self.call("Runtime.getHeapUsage")

    def bring_to_front(self) -> None:
        self.call("Page.bringToFront")

    def add_init_script(self, source: str) -> str:
        """``Page.addScriptToEvaluateOnNewDocument``: ``source`` runs in every document this page
        loads from now on (reloads included), before any of the document's own scripts. Returns
        the script's identifier."""
        return self.call("Page.addScriptToEvaluateOnNewDocument", {"source": source}).get("identifier", "")

    def set_focus_emulation(self, enabled: bool = True) -> None:
        """``Emulation.setFocusEmulationEnabled``: the page behaves as focused even when its window
        is not (headless Chrome, or a window behind others), so key events reach the focused element."""
        self.call("Emulation.setFocusEmulationEnabled", {"enabled": enabled})

    def detach(self) -> None:
        """Drops the DevTools connection; the tab stays open."""
        try:
            self._conn.close(timeout=1.0)
        except OSError:
            pass
        self._reader.join(2)

    def close(self) -> None:
        """Closes the tab and the connection."""
        try:
            self.call("Page.close", timeout=5)
        except CdpError:
            if self.browser is not None and self.target_id:
                self.browser.close_target(self.target_id)
        self.detach()
        if self.browser is not None and self in self.browser._pages:
            self.browser._pages.remove(self)

    def __enter__(self) -> "Page":
        return self

    def __exit__(self, *exc) -> None:
        self.detach()


def _key_info(name: str) -> tuple[str, str, int, str, int] | None:
    if name in KEYS:
        return KEYS[name]
    alias = _KEY_ALIASES.get(name.lower())
    if alias:
        return KEYS[alias]
    match = re.fullmatch(r"(?:Key([A-Z])|Digit([0-9]))", name)
    if match:
        return KEYS[(match.group(1) or match.group(2)).lower()]
    if len(name) == 1 and name.lower() in KEYS:
        return KEYS[name.lower()]
    return None


def _remote_value(remote: dict) -> Any:
    if "value" in remote:
        return remote["value"]
    special = remote.get("unserializableValue")
    if special is not None:
        if special.endswith("n"):
            return int(special[:-1])
        return {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf"), "-0": -0.0}.get(special)
    return None


def _remote_text(remote: dict) -> str:
    if "value" in remote:
        value = remote["value"]
        return value if isinstance(value, str) else json.dumps(value)
    return str(remote.get("unserializableValue") or remote.get("description") or remote.get("type", ""))


def console_entry(event: dict) -> dict | None:
    """A console line (as ``Page.console`` keeps it) from one DevTools event, or None for other events."""
    return _console_entry(event)


def _console_entry(event: dict) -> dict | None:
    method, params = event.get("method"), event.get("params", {})
    if method == "Runtime.consoleAPICalled":
        frames = (params.get("stackTrace") or {}).get("callFrames") or [{}]
        return {"source": "console", "level": params.get("type", "log"),
                "text": " ".join(_remote_text(arg) for arg in params.get("args", [])),
                "timestamp": params.get("timestamp", 0.0), "url": frames[0].get("url", "")}
    if method == "Runtime.exceptionThrown":
        details = params.get("exceptionDetails", {})
        exception = details.get("exception") or {}
        text = exception.get("description") or details.get("text", "")
        return {"source": "exception", "level": "error", "text": text, "timestamp": params.get("timestamp", 0.0),
                "url": details.get("url", "")}
    if method == "Log.entryAdded":
        entry = params.get("entry", {})
        return {"source": "log", "level": entry.get("level", "info"), "text": entry.get("text", ""),
                "timestamp": entry.get("timestamp", 0.0), "url": entry.get("url", "")}
    return None
