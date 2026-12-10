# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared helpers of the tests that run the browser build (tests/integration/test_web_*.py).

The build is taken from ``dist/web`` (or ``K2C_WEB_ROOT``); it is served once per test process
by ``k2c.webserve`` on a free port, and every instance is a Chrome with a profile of its own
(``k2c.webrun``). The tests run only when ``K2C_RUN_WEB=1`` (the ``web`` suites set it), because
they start browsers and take minutes.
"""
from __future__ import annotations

import atexit
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = os.environ.get("K2C_RUN_WEB") == "1"
SKIP_REASON = "runs the browser build in Chrome; run with `python -m k2c test web`"
HEADED = os.environ.get("K2C_WEB_HEADED") == "1"

_SERVER = None
_INSTANCES: list = []


def build_root() -> Path:
    return Path(os.environ.get("K2C_WEB_ROOT") or ROOT / "dist" / "web")


def prerequisites() -> str | None:
    """None when the tests can run here, else why not."""
    if not (build_root() / "k2c-build.json").is_file():
        return f"no browser build in {build_root()} (python -m k2c build --target web)"
    from k2c import cdp
    from k2c.androidsdk import ToolError
    try:
        cdp.find_chrome()
    except ToolError as error:
        return str(error).splitlines()[0]
    return None


def site() -> str:
    """The URL the build is served at (started on first use, stopped when the process ends)."""
    global _SERVER
    if _SERVER is None:
        from k2c import webserve
        _SERVER = webserve.serve(build_root(), port=0)
        atexit.register(_SERVER.close)
    return _SERVER.url


def launch(name: str, player: str | None = None, settings: dict[str, str] | None = None, **options):
    """A fresh browser instance of the game; ``settings`` are the game's ``K2C_*`` settings."""
    from k2c import webrun
    merged = dict(settings or {})
    if player:
        merged["K2C_PLAYER_NAME"] = player
    options.setdefault("headless", not HEADED)
    instance = webrun.launch(site(), name, settings=merged, **options)
    _INSTANCES.append(instance)
    return instance


def kill_all() -> None:
    while _INSTANCES:
        instance = _INSTANCES.pop()
        try:
            instance.kill()
        except Exception:
            pass


atexit.register(kill_all)


def wait_until(check, timeout: float = 30.0, step: float = 0.25, what: str = "condition"):
    """The first truthy value of ``check()``; AssertionError when none comes within ``timeout``."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = check()
        if last:
            return last
        time.sleep(step)
    raise AssertionError(f"{what} did not come true within {timeout:.0f}s (last: {last!r})")


def boot_line(instance, timeout: float = 20.0) -> str:
    """The mod's start-up line in the browser console (``[k2c-web] boot: ...``), or "" when it does
    not come. The console reaches the test through DevTools and the game's boot event through the
    automation channel: either may be first, so the line is waited for."""
    deadline = time.monotonic() + timeout
    while True:
        for line in instance.read_log().splitlines():
            if "[k2c-web] boot" in line:
                return line
        if time.monotonic() >= deadline:
            return ""
        time.sleep(0.2)


# -- what the rig-based tests need, for browser instances ------------------------------------------

#: How long a page may take to load the game and to dial the automation runner.
LOAD_TIMEOUT = 600
DIAL_TIMEOUT = 300


def start(name: str, player: str | None = None, settings: dict[str, str] | None = None, **options):
    """A browser instance whose game runs and whose automation client is connected: (instance, client)."""
    instance = launch(name, player, settings, **options)
    instance.wait_state("running", timeout=LOAD_TIMEOUT)
    return instance, instance.client(timeout=DIAL_TIMEOUT)


def back_after_reload(instance, mark: int | None = None):
    """After the page reloaded itself (or was reloaded): the game runs again; its new client."""
    if mark is not None:
        instance.wait_reloaded(mark, timeout=180)
    instance.wait_state("running", timeout=LOAD_TIMEOUT)
    return instance.client(timeout=DIAL_TIMEOUT)


def relay_missing() -> str | None:
    """None when a local relay can run here (Go, or a relay built before), else why not."""
    import shutil
    from k2c import relaydev
    if shutil.which("go") is None and not relaydev.BINARY.is_file():
        return "Go toolchain not installed (needed to build the relay in services/relay/)"
    return None


class BrowserInstances:
    """``tests/integration/test_multiplayer.py``'s ``_Instances`` for browser instances: named
    instances with their clients, always cleaned up (quit, the connection closes, then the browser)."""

    def __init__(self):
        self.instances = {}
        self.games = {}

    def start(self, name: str, player: str):
        instance, game = start(name, player)
        self.instances[name] = instance
        self.games[name] = game
        return game

    def close(self):
        for game in self.games.values():
            try:
                game.quit()
            except Exception:
                pass
        for instance in self.instances.values():
            instance.wait(30)
        for game in self.games.values():
            game.close()
        for instance in self.instances.values():
            instance.kill()


def player_coins(game) -> int:
    return int(game.request("player")["coins"])


def ensure_coins(game, minimum: int) -> dict:
    """At least ``minimum`` coins in the monarch's purse, so that paying can be seen in the count.
    A new campaign's purse depends on the level's data; when it holds fewer, the debug console's
    ``coins`` command (docs/port/debug-console.md) adds them, and the console is switched off again.
    Returns what was done: ``before``, ``added``."""
    before = player_coins(game)
    if before >= minimum:
        return {"before": before, "added": 0}
    game.request("cheats", value=1)
    try:
        answer = game.request("cheat", text=f"coins {minimum - before}", what="direct", wait=30, timeout=90)
    finally:
        game.request("cheats", value=0)
    if answer.get("status") != "done":
        raise AssertionError(f"could not give the monarch coins to pay with: {answer}")
    return {"before": before, "added": minimum - before}


def hold_keys(page, keys: tuple[str, ...], seconds: float, sample=None, every: float = 0.2) -> list:
    """Holds ``keys`` down (DevTools key events, in that order, with Shift as a modifier of the keys
    after it) for ``seconds``, then lets them go in reverse order. ``sample()`` is called every
    ``every`` seconds meanwhile; its values are returned."""
    from k2c import cdp
    modifiers, pressed, samples = 0, [], []
    try:
        for key in keys:
            page.key(key, kind="down", modifiers=modifiers)
            pressed.append((key, modifiers))
            name = cdp._key_info(key)[0] if cdp._key_info(key) else key
            modifiers |= cdp._MODIFIER_BITS.get(name, 0)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if sample is not None:
                samples.append(sample())
            time.sleep(every)
    finally:
        for key, held_modifiers in reversed(pressed):
            page.key(key, kind="up", modifiers=held_modifiers)
    return samples


KEY_RECORDER = """(() => {
    if (window.__k2cKeys) return window.__k2cKeys.length;
    window.__k2cKeys = [];
    for (const type of ['keydown', 'keyup']) {
        window.addEventListener(type, (event) => window.__k2cKeys.push({type, key: event.key, code: event.code,
            target: event.target && (event.target.id || event.target.tagName)}), {capture: true, passive: true});
    }
    return 0;
})()"""


#: Counts the page's effect plays at the Web Audio API (an init script: it must be there before the
#: engine makes its audio context). Every AudioBufferSourceNode that is started is one play; it is
#: "heard" when it had its sound (a buffer) when it started, "silent" when it started without one
#: and nobody stopped it: such a source ends at once (Chrome: in its first render quantum), and a
#: buffer given to it later (``late_given``) is never played. ``window.__k2cEffects()`` returns the
#: counts, the files of the silent plays, how long after their start their sound came (-1: never)
#: and the times (ms since the page started) of the first and last ten silent ones.
EFFECT_PLAYS = """(() => {
  if (window.__k2cEffects) return;
  const counts = {started: 0, heard: 0, silent: 0, stopped_empty: 0, late_given: 0}, silent = {}, times = [], delays = [];
  const fileOf = new WeakMap(), dataFile = new WeakMap();
  const realFetch = window.fetch;
  window.fetch = function (input) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    return realFetch.apply(this, arguments).then((response) => {
      if (/[.]ogg$/.test(url)) {
        const read = response.arrayBuffer.bind(response);
        response.arrayBuffer = () => read().then((data) => { dataFile.set(data, url.replace(/^.*[/]audio[/]/, '')); return data; });
      }
      return response;
    });
  };
  const decode = BaseAudioContext.prototype.decodeAudioData;
  BaseAudioContext.prototype.decodeAudioData = function (data, ok, fail) {
    const file = dataFile.get(data) || '?';
    return decode.call(this, data, (buffer) => { fileOf.set(buffer, file); if (ok) ok(buffer); return buffer; }, fail);
  };
  const property = Object.getOwnPropertyDescriptor(AudioBufferSourceNode.prototype, 'buffer');
  Object.defineProperty(AudioBufferSourceNode.prototype, 'buffer', {configurable: true, enumerable: property.enumerable,
    get() { return property.get.call(this); },
    set(value) {
      const play = this.__k2cPlay;
      if (play && value) {
        play.file = fileOf.get(value) || '?';
        if (!play.sound) play.late_ms = Math.round(performance.now() - play.at);
        if (!play.ended) play.late = true;
      }
      property.set.call(this, value);
    }});
  const start = AudioBufferSourceNode.prototype.start, stop = AudioBufferSourceNode.prototype.stop;
  AudioBufferSourceNode.prototype.start = function () {
    if (!this.__k2cPlay) {
      const node = this, play = this.__k2cPlay = {ended: false, at: performance.now(), sound: !!property.get.call(this)};
      counts.started++;
      node.addEventListener('ended', () => {
        play.ended = true;
        if (play.sound) { counts.heard++; return; }
        if (play.stopped) { counts.stopped_empty++; return; }
        counts.silent++;
        if (play.late) counts.late_given++;
        // The file is known once the decode the play waited for ends (it may end after the play did).
        setTimeout(() => {
          silent[play.file || '?'] = (silent[play.file || '?'] || 0) + 1;
          if (delays.length < 200) delays.push(play.late_ms === undefined ? -1 : play.late_ms);
        }, 2000);
        times.push(Math.round(performance.now()));
      });
    }
    return start.apply(this, arguments);
  };
  AudioBufferSourceNode.prototype.stop = function () {
    if (this.__k2cPlay) this.__k2cPlay.stopped = true;
    return stop.apply(this, arguments);
  };
  window.__k2cEffects = () => ({...counts, silent_files: silent, silent_sound_after_ms: delays, first_silent: times.slice(0, 10), last_silent: times.slice(-10)});
})();"""


class WebTouch:
    """``k2c.touch.Touch``'s interface for a browser page, so the Android touch driver's steps
    (``k2c.touch.Smoke``) run unchanged in a phone-sized Chrome.

    Positions are in the pixels of the mod's ``touch target`` lines and of its in-game touch line:
    the game's screen pixels times ``scale``, the factor that line reports ("x1.5 to device"). On
    the page they become CSS pixels of the canvas (``WebInstance.canvas_geometry``), which is what
    DevTools touch events take.
    """

    def __init__(self, page, geometry: dict, scale: float = 1.0):
        self.page = page
        self.geometry = geometry
        self.scale = scale or 1.0

    @property
    def width(self) -> int:
        return round(self.geometry["buffer"][0] * self.scale)

    @property
    def height(self) -> int:
        return round(self.geometry["buffer"][1] * self.scale)

    def css(self, x: float, y: float) -> tuple[float, float]:
        """CSS position of a point given in touch-target pixels."""
        g = self.geometry
        return (g["left"] + x / self.scale * g["css"][0] / g["buffer"][0],
                g["top"] + y / self.scale * g["css"][1] / g["buffer"][1])

    def px(self, x: float, y: float) -> tuple[int, int]:
        """Pixel position of a point given relative to the screen (clamped to it)."""
        return (min(self.width - 1, max(0, round(x * self.width))), min(self.height - 1, max(0, round(y * self.height))))

    def tap_px(self, x: int, y: int) -> None:
        self.page.tap(*self.css(x, y), hold=0.08)

    def tap(self, x: float, y: float) -> None:
        self.tap_px(*self.px(x, y))

    def swipe_px(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self.page.drag(*self.css(x1, y1), *self.css(x2, y2), duration=ms / 1000)

    def swipe(self, x1: float, y1: float, x2: float, y2: float, ms: int = 300) -> None:
        self.swipe_px(*self.px(x1, y1), *self.px(x2, y2), ms)

    def hold_px(self, x: int, y: int, ms: int = 1000) -> None:
        self.page.drag(*self.css(x, y), *self.css(x, y), duration=0.02, steps=1, hold=ms / 1000)

    def hold(self, x: float, y: float, ms: int = 1000) -> None:
        self.hold_px(*self.px(x, y), ms)

    def drag_hold_px(self, x1: int, y1: int, x2: int, y2: int, hold_ms: int = 1500, moves: int = 6) -> None:
        """Finger down, a quick move in ``moves`` steps, held still for ``hold_ms``, then lifted."""
        self.page.drag(*self.css(x1, y1), *self.css(x2, y2), duration=0.1, steps=moves, hold=hold_ms / 1000)

    def back(self) -> None:
        raise NotImplementedError("a page has no Android back key (docs/port/android-input.md, 'In a browser')")

    def tap_rect(self, rect: tuple[int, int, int, int]) -> None:
        x, y, w, h = rect
        self.tap_px(x + w // 2, y + h // 2)


#: The in-game touch line's screen and scale: "game screen 1830x824 (x1 to device)".
GAME_SCREEN = re.compile(r"game screen (\d+)x(\d+) \(x([\d.]+) to device\)")


def touch_scale(lines) -> float:
    """The factor of the newest in-game touch line between game pixels and touch-target pixels (1 if none)."""
    for line in reversed(list(lines)):
        match = GAME_SCREEN.search(line)
        if match:
            return float(match.group(3)) or 1.0
    return 1.0
