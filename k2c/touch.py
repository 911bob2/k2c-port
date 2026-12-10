# SPDX-License-Identifier: AGPL-3.0-or-later
"""Touch input on an Android device, and a smoke run that plays the port by touch alone.

    from k2c.device import Device
    from k2c import touch
    device = Device.pick()
    print(touch.touch_smoke(device))      # fresh start -> biome select -> game -> move/pay/menu

Coordinates are relative to the screen as the game sees it (landscape, 0..1 from the top left)
unless a method name ends in ``_px``. ``adb shell input`` is single-touch, which the game's
touch scheme needs nothing beyond: a drag that is held is "walk/gallop", a drag down is "pay",
the top-left corner opens the pause menu (see docs/port/android-input.md). ``input swipe`` lifts the
finger at the end and moves slowly, which the game does not take for a held drag; ``drag_hold``
uses ``input motionevent`` to put the finger down, move it and keep it there.

The game side helps the driver: on Android the mod writes ``[K2C] touch target <name> <x> <y>
<w> <h>`` lines (screen pixels) for the buttons of the screen that is up, and trace lines for
what touch did (``biome select: tap continue on BiomeSelect``, ``touch: handler h=1 ...``,
``touch: menu open``). The smoke run waits for those lines, so it checks the game's reaction,
not only that adb delivered the input.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .device import PORT_ACTIVITY, PORT_PACKAGE, Device

TRACE = "[K2C] "
TARGET = re.compile(r"touch target (\S+) (-?\d+) (-?\d+) (\d+) (\d+)(?: \((.*)\))?")
UI_REPORTED = re.compile(r"touch: (\d+) ui buttons reported")
SIZE = re.compile(r"(?:Override|Physical) size: (\d+)x(\d+)")
HANDLER = re.compile(r"touch: handler h=(-?[\d.]+) gallop=(\w+) pay=(\w+) ability=(\w+) touches=(\d+)"
                     r"(?: monarch x=(-?[\d.]+) coins=(-?\d+))?")
TEXT_FIELD = re.compile(r"touch: text field (.+?) focused: soft keyboard (open|not open) "
                        r"\(supported (\w+), in-place editing (\w+)")
GAME_INFO = re.compile(r"in-game touch (\w+).*?deadzone (\d+)-(\d+) px, menu corner (\d+) px")
#: How long a swipe over a carousel takes: an unhurried finger. The game has to see the finger
#: down, moving and up in separate frames, so a quick flick is lost on a device that stutters.
SWIPE_MS = 450


def screen_size(device: Device) -> tuple[int, int]:
    """(width, height) of the screen in landscape, from ``wm size`` (an override wins)."""
    return landscape(device.shell("wm size"))


def landscape(wm_size: str) -> tuple[int, int]:
    sizes = SIZE.findall(wm_size)
    if not sizes:
        raise ValueError(f"no screen size in {wm_size!r}")
    override = re.search(r"Override size: (\d+)x(\d+)", wm_size)
    width, height = (int(v) for v in (override.groups() if override else sizes[0]))
    return max(width, height), min(width, height)


@dataclass
class Touch:
    """Taps, swipes, holds and the back key on one device."""
    device: Device
    width: int
    height: int

    @classmethod
    def of(cls, device: Device) -> "Touch":
        return cls(device, *screen_size(device))

    def px(self, x: float, y: float) -> tuple[int, int]:
        """Pixel position of a point given relative to the screen (clamped to it)."""
        return (min(self.width - 1, max(0, round(x * self.width))),
                min(self.height - 1, max(0, round(y * self.height))))

    def _input(self, *args: object) -> None:
        self.device.shell("input " + " ".join(str(a) for a in args), timeout=60)

    def tap_px(self, x: int, y: int) -> None:
        self._input("tap", int(x), int(y))

    def tap(self, x: float, y: float) -> None:
        self.tap_px(*self.px(x, y))

    def swipe_px(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self._input("swipe", int(x1), int(y1), int(x2), int(y2), int(ms))

    def swipe(self, x1: float, y1: float, x2: float, y2: float, ms: int = 300) -> None:
        self.swipe_px(*self.px(x1, y1), *self.px(x2, y2), ms)

    def hold_px(self, x: int, y: int, ms: int = 1000) -> None:
        """A long press: a swipe that starts and ends on the same point."""
        self.swipe_px(x, y, x, y, ms)

    def hold(self, x: float, y: float, ms: int = 1000) -> None:
        self.hold_px(*self.px(x, y), ms)

    def drag_hold_px(self, x1: int, y1: int, x2: int, y2: int, hold_ms: int = 1500, moves: int = 6) -> None:
        """Finger down, a quick move in ``moves`` steps, held still for ``hold_ms``, then lifted."""
        parts = [f"input motionevent DOWN {int(x1)} {int(y1)}"]
        for i in range(1, moves + 1):
            x, y = round(x1 + (x2 - x1) * i / moves), round(y1 + (y2 - y1) * i / moves)
            parts.append(f"input motionevent MOVE {x} {y}")
        parts.append(f"sleep {hold_ms / 1000:g}")
        parts.append(f"input motionevent UP {int(x2)} {int(y2)}")
        self.device.shell("; ".join(parts), timeout=60 + hold_ms // 1000)

    def back(self) -> None:
        self._input("keyevent", "KEYCODE_BACK")

    def tap_rect(self, rect: tuple[int, int, int, int]) -> None:
        """Tap the middle of an (x, y, w, h) rectangle in screen pixels."""
        x, y, w, h = rect
        self.tap_px(x + w // 2, y + h // 2)


def targets(lines: Iterable[str]) -> dict[str, tuple[int, int, int, int]]:
    """Latest ``touch target`` rectangle per name."""
    found = {}
    for line in lines:
        match = TARGET.search(line)
        if match:
            found[match.group(1)] = tuple(int(v) for v in match.groups()[1:5])
    return found


def ui_buttons(lines: list[str]) -> tuple[int, list[tuple[str, tuple[int, int, int, int], str]]]:
    """The newest ``ui`` button report: (index of its summary line, [(name, rect, object name)]).

    The mod logs one ``touch target ui.<name> ...`` line per tappable button, then
    ``touch: N ui buttons reported``; the index is -1 when there is no report yet.
    """
    for end in range(len(lines) - 1, -1, -1):
        if UI_REPORTED.search(lines[end]):
            buttons = []
            for line in reversed(lines[:end]):
                match = TARGET.search(line)
                if not match or not match.group(1).startswith("ui."):
                    break
                buttons.append((match.group(1), tuple(int(v) for v in match.groups()[1:5]), match.group(6) or ""))
            return end, buttons[::-1]
    return -1, []


def handler_samples(lines: Iterable[str]) -> list[dict]:
    """The in-game touch handler state lines as dicts (h, gallop, pay, x, coins)."""
    samples = []
    for line in lines:
        match = HANDLER.search(line)
        if match:
            h, gallop, pay, ability, touches, x, coins = match.groups()
            samples.append({"h": float(h), "gallop": gallop == "True", "pay": pay == "True", "ability": ability == "True",
                            "touches": int(touches), "x": float(x) if x is not None else None,
                            "coins": int(coins) if coins is not None else None})
    return samples


class GameLog:
    """The mod's trace lines from the device log, read again on every poll."""

    def __init__(self, fetch: Callable[[], list[str] | None]):
        self._fetch = fetch
        self.lines: list[str] = []

    @classmethod
    def of(cls, device: Device) -> "GameLog":
        def fetch() -> list[str] | None:
            # Only the mod's lines (a plain word: adb passes the pattern through the device's
            # shell). A slow answer is not an error (the emulator can stall while an island
            # loads): the next poll asks again.
            try:
                raw = device.adb("logcat", "-d", "-v", "raw", "-s", "Unity:I", "-e", "K2C",
                                 timeout=60, check=False)
            except subprocess.TimeoutExpired:
                return None
            return raw.replace("\r\n", "\n").split("\n")
        return cls(fetch)

    def poll(self) -> list[str]:
        fetched = self._fetch()
        if fetched is not None:
            self.lines = [line[line.index(TRACE) + len(TRACE):].strip() if TRACE in line else line.strip()
                          for line in fetched if TRACE in line]
        return self.lines

    def mark(self) -> int:
        return len(self.poll())

    def since(self, mark: int) -> list[str]:
        return self.lines[mark:]

    def wait(self, pattern: str, timeout: float, after: int = 0, interval: float = 1.0) -> re.Match | None:
        """First line after index ``after`` that matches ``pattern``, polling until ``timeout``."""
        regex = re.compile(pattern)
        deadline = time.monotonic() + timeout
        while True:
            for line in self.poll()[after:]:
                match = regex.search(line)
                if match:
                    return match
            if time.monotonic() >= deadline:
                return None
            time.sleep(interval)


@dataclass
class Step:
    name: str
    ok: bool = False
    detail: str = ""
    evidence: list = field(default_factory=list)
    seconds: float = 0.0


class Smoke:
    """The touch-only run, step by step; each step records what the game logged in reply."""

    def __init__(self, device: Device, client=None, log: GameLog | None = None, touch: Touch | None = None,
                 sleep: Callable[[float], None] = time.sleep, out_dir: Path | None = None):
        self.device = device
        self.client = client
        self.out_dir = out_dir
        self.log = log or GameLog.of(device)
        self.touch = touch or Touch.of(device)
        self.sleep = sleep
        self.steps: list[Step] = []
        self.info: dict = {}

    # -- plumbing --------------------------------------------------------------------------
    def run_step(self, name: str, action: Callable[[Step], None]) -> bool:
        step = Step(name)
        started = time.monotonic()
        mark = self.log.mark()
        try:
            action(step)
        except Exception as error:  # a broken step is a failed step, the report still comes back
            step.ok, step.detail = False, f"{type(error).__name__}: {error}"
        step.seconds = round(time.monotonic() - started, 1)
        step.evidence = step.evidence or self.log.since(mark)[-12:]
        if self.client is not None:
            try:
                state = self.client.state()
                step.evidence.append({key: state.get(key) for key in ("program_state", "game_state", "coins", "day")})
            except Exception as error:
                step.evidence.append(f"automation state unavailable: {error}")
        self.steps.append(step)
        return step.ok

    def expect(self, step: Step, pattern: str, timeout: float, after: int, what: str) -> re.Match | None:
        match = self.log.wait(pattern, timeout, after)
        if match:
            step.evidence.append(match.string)
        else:
            step.detail = (step.detail + "; " if step.detail else "") + f"no '{what}' within {timeout:.0f} s"
        return match

    def target(self, name: str) -> tuple[int, int, int, int] | None:
        return targets(self.log.lines).get(name)

    # -- steps -----------------------------------------------------------------------------
    def launch(self, step: Step, fresh: bool) -> None:
        self.device.stop(PORT_PACKAGE)
        if fresh:
            self.device.shell(f"pm clear {PORT_PACKAGE}", timeout=120)
        self.device.clear_log()
        self.device.launch(PORT_PACKAGE, PORT_ACTIVITY)
        after = 0
        dismiss_system_hints(self.device, self.touch, self.sleep)
        match, waited = None, 0
        while match is None and waited < 120:
            # Another app's "isn't responding" dialog (System UI on a loaded emulator) keeps the
            # game from getting its window. It is answered with "Wait" and noted.
            blocked = self.device.wait_out_foreign_dialog(PORT_PACKAGE)
            if blocked:
                step.evidence.append(f"answered Wait on the dialog '{blocked} isn't responding'")
            match = self.log.wait(r"touch: Android touch screen, touch paths on", 15, after)
            waited += 15
        if match:
            step.evidence.append(match.string)
        else:
            step.detail = "no 'touch paths on' within 120 s"
        step.ok = match is not None

    def prompts(self, step: Step) -> None:
        scheme = self.expect(step, r"touch: control scheme \w+ -> Touch", 300, 0, "control scheme Touch")
        layout = self.expect(step, r"biome select: touch buttons", 300, 0, "touch layout")
        select = self.expect(step, r"touch target select .*\(BiomeSelect\)", 300, 0, "biome select tap target")
        step.ok = bool(scheme and layout and select)
        self.sleep(2.0)  # let the first screen finish its entrance before the first swipe

    def swipe(self, step: Step, screen: str, direction: str) -> None:
        area = self.target("swipe")
        if area is None:
            step.detail = "no swipe area reported"
            return
        x, y, w, h = area
        cy = y + h // 2
        # The carousel turns one item per half item width of finger travel, and an item is about
        # 40 % of the screen wide: 30 % of travel is one and a half steps, so one turn with half a
        # step to spare either way. (40 % was exactly two steps less the few pixels a drag loses
        # before it starts: one turn on a smooth device, two when frames stutter.)
        left, right = x + w * 35 // 100, x + w * 65 // 100
        turned = "right" if direction == "left" else "left"
        reaction = rf"swipe \(\w+\) turned {screen} {turned}|swipe ignored"
        again: list[str] = []
        for attempt in (1, 2, 3):
            mark = self.log.mark()
            if direction == "left":
                self.touch.swipe_px(right, cy, left, cy, SWIPE_MS)
            else:
                self.touch.swipe_px(left, cy, right, cy, SWIPE_MS)
            match = self.log.wait(reaction, 10 if attempt == 1 else 6, mark)
            step.ok = match is not None and "ignored" not in match.group(0)
            if match is not None:
                step.evidence.append(match.string)
            if step.ok:
                # Every turn this swipe caused, not only the first line: the finger is up by now.
                self.sleep(0.7)
                self.log.poll()
                turns = [line for line in self.log.since(mark) if re.search(rf"swipe \(\w+\) turned {screen}", line)]
                if len(turns) != 1:
                    step.ok = False
                    step.detail = f"one swipe turned the carousel {len(turns)} times"
                    step.evidence = turns
                break
            # A player would swipe again: the game was still busy (the screen sliding in), or it
            # never noticed the finger. The second happens on a device that stalls for longer
            # than a swipe takes (an emulator on a PC busy with something else): down, move and
            # up all arrive within one frame, and the game cannot see a drag in that.
            again.append("ignored by the game (screen busy)" if match is not None else "not noticed by the game")
            self.sleep(1.5)
        if again:
            step.detail = (step.detail + "; " if step.detail else "") + \
                (f"swiped {len(again) + 1} times: " if step.ok else f"no 'carousel turned {turned}' after {len(again)} swipes: ") + \
                ", ".join(f"swipe {number} {why}" for number, why in enumerate(again, 1))

    def biome_shown(self) -> int | None:
        """The biome the select carousel stands on, from the game's own lines (None: never turned)."""
        self.log.poll()
        for line in reversed(self.log.lines):
            found = re.search(r"turned BiomeSelect \w+ -> biome (-?\d+)", line)
            if found:
                return int(found.group(1))
        return None

    def first_biome_again(self, step: Step) -> None:
        """Before the biome is chosen, return the carousel to base biome 0 so the smoke run is
        deterministic and does not depend on promotion behavior. When an earlier swipe went missing
        or the carousel stands elsewhere for any other reason, it is turned back the way a player
        would, by the shorter way round, and the step says so."""
        shown, swipes = self.biome_shown(), 0
        if shown is None:
            step.ok, step.detail = True, "the carousel never turned"
            return
        while shown != 0 and swipes < 6:
            # A finger moving right turns the carousel left, which counts the biomes down.
            self.swipe(step, "BiomeSelect", "right" if 0 < shown <= 3 else "left")
            swipes += 1
            self.sleep(1.0)
            shown = self.biome_shown()
        step.ok = shown == 0
        step.detail = f"the carousel stands on biome {shown}" + (f" after {swipes} swipe(s) back" if swipes else "")

    def tap_button(self, step: Step, button: str, screen: str, reaction: str, timeout: float = 15) -> None:
        rect = self.target(button)
        if rect is None:
            step.detail = f"no '{button}' target reported for {screen}"
            return
        mark = self.log.mark()
        self.touch.tap_rect(rect)
        step.ok = self.expect(step, reaction, timeout, mark, reaction) is not None

    def wait_targets(self, screen: str, after: int, timeout: float = 20) -> bool:
        """The biome select reports its tap targets once a screen has finished scrolling in."""
        return self.log.wait(rf"touch target select .*\({screen}\)", timeout, after) is not None

    def game_loaded(self, step: Step) -> None:
        """The island loaded and in-game touch is on (the game logs its touch settings)."""
        state = self.expect(step, r"touch: game state \w+ -> (Intro|Playing|Menu)", 420, 0, "game loaded")
        info = self.expect(step, GAME_INFO.pattern, 60, 0, "in-game touch summary")
        if info:
            self.info.update(touch=info.group(1), inner=int(info.group(2)), outer=int(info.group(3)), corner=int(info.group(4)))
        step.ok = bool(state and info and info.group(1) == "enabled")

    def end_intro(self, step: Step) -> None:
        """The intro (the boat) waits until the player moves: a held drag ends it."""
        mark = self.log.mark()
        if any(re.search(r"touch: game state \w+ -> (Playing|Menu)", line) for line in self.log.lines):
            step.ok, step.detail = True, "no intro"
            return
        cx, cy = self.touch.width // 2, self.touch.height * 6 // 10
        self.info["intro_ended_at"] = mark
        self.touch.drag_hold_px(cx, cy, cx + (self.info["inner"] + self.info["outer"]) // 2, cy, 2500)
        step.ok = self.expect(step, r"touch: game state Intro -> (Playing|Menu)", 30, mark, "intro ended") is not None

    def no_first_run_popups(self, step: Step, watch: float = 60) -> None:
        """The game used to open the pause menu by itself after a new campaign's first move, with
        the cloud-save login and then a DLC promotion on top. The port offers neither
        (docs/port/patches.md, "Online services"): for ``watch`` seconds after the intro no menu, no
        login, no promotion may open. Screenshots at 5, 30 and 60 s (``first-minute-*.png``)."""
        mark = self.info.get("intro_ended_at", 0)
        started = time.monotonic()
        shots = [5.0, 30.0, watch]
        seen: list[str] = []
        while time.monotonic() - started < watch:
            lines = self.log.poll()[mark:]
            seen = [line for line in lines if line.startswith("touch: menu open")
                    or line.startswith("touch: DLC promotion popup open")
                    or re.search(r"touch target ui\.(OnContinueClick|OnButtonManagePlayfabAccount)\b", line)]
            if seen:
                break
            if shots and time.monotonic() - started >= shots[0]:
                self.screenshot(f"first-minute-{int(shots.pop(0))}s", step)
            self.sleep(1.0)
        if not seen and shots:
            self.screenshot(f"first-minute-{int(shots[-1])}s", step)
        if seen:
            self.screenshot("first-minute-popup", step)
        step.evidence.extend(seen[:6])
        step.ok = not seen
        step.detail = (f"nothing opened by itself in {watch:.0f} s after the first move" if step.ok
                       else "opened by itself: " + "; ".join(seen[:3]))

    def menu_has_no_dead_ends(self, step: Step, opened_at: int) -> None:
        """The pause menu's report (after it opened at ``opened_at``) has no CLOUD SAVE LOGIN
        (``ui.OnButtonManagePlayfabAccount``), no login popup (``ui.OnContinueClick``) and no DLC
        promotion; screenshot ``pause-menu``."""
        controls: list = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            index, controls = ui_buttons(self.log.poll())
            if index >= opened_at and pick(controls, r"^ui\.OnButtonContinue$"):
                break
            self.sleep(1.0)
        self.sleep(1.0)
        self.screenshot("pause-menu", step)
        names = [name for name, _, _ in controls]
        dead = [name for name in names if re.match(r"ui\.(OnButtonManagePlayfabAccount|OnContinueClick)$", name)]
        promo = [line for line in self.log.poll()[opened_at:] if line.startswith("touch: DLC promotion popup open")]
        step.evidence.append({"controls": names})
        step.ok = "ui.OnButtonContinue" in names and not dead and not promo
        step.detail = (f"{len(names)} controls, Resume Game {'ui.OnButtonContinue' in names}"
                       + (f"; dead ends shown: {dead + promo}" if dead or promo else "; no cloud-save login, no promotion"))

    def screenshot(self, name: str, step: Step) -> None:
        if self.out_dir is None:
            return
        path = self.out_dir / f"{name}.png"
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self.device.screenshot(path)
            step.evidence.append(f"screenshot {path}")
        except Exception as error:  # evidence only
            step.evidence.append(f"screenshot failed: {error}")

    def game(self, step: Step) -> None:
        step.ok = self.expect(step, r"touch: game state \w+ -> Playing", 120, 0, "game Playing") is not None

    def drag(self, step: Step, distance: float, hold_ms: int, want_gallop: bool) -> None:
        cx, cy = self.touch.width // 2, self.touch.height * 6 // 10
        mark = self.log.mark()
        self.touch.drag_hold_px(cx, cy, min(self.touch.width - 1, round(cx + distance)), cy, hold_ms)
        self.sleep(1.5)
        samples = handler_samples(self.log.poll()[mark:])
        moving = [s for s in samples if s["h"] > 0]
        xs = [s["x"] for s in samples if s["x"] is not None]
        galloping = any(s["gallop"] for s in moving)
        step.evidence.extend(self.log.lines[mark:][-8:])
        moved = bool(xs) and max(xs) - xs[0] > 0.3
        step.ok = bool(moving) and moved and (galloping == want_gallop or (want_gallop and galloping))
        step.detail = f"{len(moving)} moving samples, x {xs[0] if xs else '?'} -> {max(xs) if xs else '?'}, gallop {galloping}"

    def pay(self, step: Step) -> None:
        cx, cy = self.touch.width // 2, self.touch.height * 4 // 10
        distance = max(60, round(self.info.get("inner", 60) * 1.6))
        mark = self.log.mark()
        self.touch.drag_hold_px(cx, cy, cx, min(self.touch.height - 1, cy + distance), 1500)
        self.sleep(1.5)
        samples = handler_samples(self.log.poll()[mark:])
        coins = [s["coins"] for s in samples if s["coins"] is not None]
        step.evidence.extend(self.log.lines[mark:][-8:])
        step.ok = any(s["pay"] for s in samples)
        step.detail = f"pay seen {step.ok}, coins {coins[0] if coins else '?'} -> {coins[-1] if coins else '?'}"

    def menu_corner(self, step: Step) -> None:
        corner = self.info.get("corner") or self.target("game.menu") and self.target("game.menu")[2]
        corner = int(corner or 120)
        mark = self.log.mark()
        self.touch.tap_px(corner // 2, corner // 2)
        step.ok = self.expect(step, r"touch: menu open", 15, mark, "menu open") is not None
        self.info["menu_opened_at"] = mark

    def resume_by_tap(self, step: Step, opened_at: int) -> None:
        """Tap Resume Game in the button report that follows the menu opening."""
        rect = None
        deadline = time.monotonic() + 15
        while rect is None and time.monotonic() < deadline:
            index, buttons = ui_buttons(self.log.poll())
            if index >= opened_at:
                found = pick(buttons, r"^ui\.OnButtonContinue$")
                rect = found[1] if found else None
                step.evidence.append({name: list(r) for name, r, _ in buttons})
            if rect is None:
                self.sleep(1.0)
        if rect is None:
            step.detail = "no Resume Game button reported after the menu opened"
            return
        mark = self.log.mark()
        self.touch.tap_rect(rect)
        step.ok = self.expect(step, r"touch: menu closed", 15, mark, "menu closed") is not None

    def back(self, step: Step, reaction: str) -> None:
        mark = self.log.mark()
        self.touch.back()
        step.ok = self.expect(step, reaction, 15, mark, reaction) is not None

    def back_keeps_touch(self, step: Step) -> None:
        """The back key on the difficulty screen goes back, and the touch buttons stay."""
        mark = self.log.mark()
        self.touch.back()
        back = self.wait_targets("BiomeSelect", mark)
        self.sleep(1.5)
        keys = [line for line in self.log.poll()[mark:] if "key prompts" in line or "control scheme -> Keyboard" in line]
        step.evidence.extend(keys)
        step.ok = back and not keys
        step.detail = ("back on the biome screen" if back else "no biome screen targets after back") + \
                      (", touch prompts kept" if not keys else ", switched to key prompts")

    # -- the run ---------------------------------------------------------------------------
    def run(self, fresh: bool = True) -> dict:
        ok = self.run_step("launch", lambda s: self.launch(s, fresh))
        ok = ok and self.run_step("touch_prompts_on_first_screen", self.prompts)
        if ok:
            self.run_step("swipe_biome_left", lambda s: self.swipe(s, "BiomeSelect", "left"))
            self.sleep(1.0)
            self.run_step("swipe_biome_right", lambda s: self.swipe(s, "BiomeSelect", "right"))
            self.sleep(1.0)
        def select(name: str, button: str, screen: str, reaction: str, next_screen: str | None) -> bool:
            mark = self.log.mark()
            done = self.run_step(name, lambda s: self.tap_button(s, button, screen, rf"biome select: tap {reaction} on {screen}"))
            if not done or next_screen is None:
                return done
            if self.wait_targets(next_screen, mark, 60):
                return True

            # The tap was taken but the next screen did not come. That is a failed step of its
            # own, with what the game logged and what the screen shows: a device that stalls
            # (an emulator starved by its host) logs nothing, a popup over the screen is in the
            # picture. Without it the run just ended, every step "ok".
            def missing(step: Step) -> None:
                step.detail = f"{next_screen} did not report its touch targets within 60 s of the tap"
                step.evidence = list(self.log.since(mark)[-15:])
                self.screenshot(f"{name}-no-{next_screen}", step)
            self.run_step(f"{name}_reaches_{next_screen}", missing)
            return False

        ok = ok and self.run_step("first_biome_before_it_is_chosen", self.first_biome_again)
        ok = ok and select("tap_select_biome", "select", "BiomeSelect", "continue", "DifficultySelect")
        if ok:
            ok = select("tap_back_from_difficulty", "back", "DifficultySelect", "back", "BiomeSelect")
            ok = ok and select("tap_select_biome_again", "select", "BiomeSelect", "continue", "DifficultySelect")
        if ok:
            ok = self.run_step("back_key_from_difficulty_keeps_touch", self.back_keeps_touch)
            self.sleep(1.0)
            ok = ok and self.run_step("swipe_after_back_key", lambda s: self.swipe(s, "BiomeSelect", "left"))
            self.sleep(1.0)
            ok = ok and self.run_step("swipe_back_to_first_biome", lambda s: self.swipe(s, "BiomeSelect", "right"))
            self.sleep(1.0)
            ok = ok and self.run_step("carousel_on_the_first_biome", self.first_biome_again)
            ok = ok and select("tap_select_biome_third_time", "select", "BiomeSelect", "continue", "DifficultySelect")
        ok = ok and select("tap_select_difficulty", "select", "DifficultySelect", "continue", "SkinSelect")
        ok = ok and select("tap_select_monarch", "select", "SkinSelect", "continue", None)
        ok = ok and self.run_step("game_loaded_with_touch", self.game_loaded)
        ok = ok and self.run_step("intro_ended_by_drag", self.end_intro)
        ok = ok and self.run_step("nothing_opens_by_itself_after_the_first_move", self.no_first_run_popups)
        ok = ok and self.run_step("game_playing", self.game)
        if ok:
            self.sleep(3.0)
            self.run_step("move_right", lambda s: self.drag(s, (self.info["inner"] + self.info["outer"]) / 2, 2500, False))
            self.run_step("gallop_right", lambda s: self.drag(s, self.info["outer"] * 1.8, 2500, True))
            self.run_step("pay", self.pay)
            if self.run_step("pause_menu_by_corner_tap", self.menu_corner):
                self.run_step("pause_menu_without_cloud_login_or_promotion",
                              lambda s: self.menu_has_no_dead_ends(s, self.info["menu_opened_at"]))
                self.run_step("resume_by_continue_tap", lambda s: self.resume_by_tap(s, self.info["menu_opened_at"]))
            self.sleep(1.0)
            if self.run_step("back_key_opens_menu", lambda s: self.back(s, r"touch: menu open")):
                self.sleep(1.5)
                self.run_step("back_key_closes_menu", lambda s: self.back(s, r"touch: menu closed"))
        return self.report()

    # The run counts as complete only if this step was reached (None: any steps, all passed).
    required_step: str | None = "back_key_closes_menu"

    def report(self) -> dict:
        return {"device": self.device.serial, "screen": [self.touch.width, self.touch.height],
                "ok": bool(self.steps) and all(step.ok for step in self.steps)
                and (self.required_step is None or any(s.name == self.required_step for s in self.steps)),
                "info": self.info,
                "steps": [{"name": s.name, "ok": s.ok, "detail": s.detail, "seconds": s.seconds,
                           "evidence": [e if isinstance(e, (str, dict)) else str(e) for e in s.evidence]} for s in self.steps]}


CODE_IN_FIELD = re.compile(r'field "([A-Z0-9]{3}-[A-Z0-9]{3})" read-only')
SAVE_LINE = re.compile(r"save on (\w+): (\w+) \((.*?)\)(?:, day (-?\d+) clock (-?[\d.]+|NaN), monarch x=(-?[\d.]+|NaN))?")


class Panel(Smoke):
    """Touch helpers for the game's menus beyond the first-run screens (the pause menu, the
    network panel, message boxes): find a control in the mod's ``ui`` reports and tap it."""

    required_step = None

    def ui_control(self, pattern: str, timeout: float = 30, after: int = 0):
        """The first control matching ``pattern`` in the newest ui report (made after ``after``)."""
        deadline = time.monotonic() + timeout
        while True:
            index, controls = ui_buttons(self.log.poll())
            found = pick(controls, pattern) if index >= after else None
            if found or time.monotonic() >= deadline:
                return found
            self.sleep(1.0)

    def ui_tap(self, step: Step, pattern: str, reaction: str | None, *, timeout: float = 30, react: float = 30,
               after: int = 0) -> re.Match | bool | None:
        control = self.ui_control(pattern, timeout, after)
        if control is None:
            index, controls = ui_buttons(self.log.lines)
            step.detail = (step.detail + "; " if step.detail else "") + \
                f"no control like /{pattern}/ (on screen: {', '.join(c[0] for c in controls)})"
            return None
        mark = self.log.mark()
        self.touch.tap_rect(control[1])
        step.evidence.append(f"tapped {control[0]} ({control[2]}) at {list(control[1])}")
        if reaction is None:
            return True
        return self.expect(step, reaction, react, mark, reaction)

    def mod_row(self, step: Step, key: str, *, timeout: float = 30, after: int = 0):
        """The row of a setting on the Mod page, by the setting's key. The page shows seven rows at
        a time and the mod reports only those (docs/port/android-input.md), so while the row is not
        reported and the page offers more below, its lower marker is tapped, as a player would."""
        pattern = rf"^ui\.K2C_Mod_{re.escape(key)}$"
        deadline = time.monotonic() + timeout
        control = self.ui_control(pattern, min(timeout, 5), after)
        for _ in range(6):
            if control is not None:
                break
            marker = self.ui_control(r"^ui\.K2C_Mod_MoreBelow$", 2)
            if marker is None:
                break
            mark = self.log.mark()
            self.touch.tap_rect(marker[1])
            step.evidence.append(f"tapped {marker[0]} to bring {key} into view")
            control = self.ui_control(pattern, 5, mark)
        if control is None:
            control = self.ui_control(pattern, max(0.0, deadline - time.monotonic()))
        return control

    def open_menu(self, step: Step) -> None:
        """Pause menu by the corner, then past the cloud-save login and promotions to the main panel."""
        corner = int(self.info.get("corner") or 312)
        mark = self.log.mark()
        self.touch.tap_px(corner // 2, corner // 2)
        if not self.expect(step, r"touch: menu open", 30, mark, "menu open"):
            return
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            index, controls = ui_buttons(self.log.poll())
            if index >= mark:
                promo = [line for line in self.log.lines if line.startswith("touch: DLC promotion popup")]
                closer = pick(controls, r"skip|^ui\.OnContinueClick$") or \
                    (bool(promo) and promo[-1].endswith("open") and pick(controls, r"cancel|close"))
                if closer:
                    mark = self.log.mark()
                    self.touch.tap_rect(closer[1])
                    step.evidence.append(f"tapped {closer[0]}")
                elif pick(controls, r"^ui\.OnButtonOpenNetMenu$"):
                    step.ok = True
                    return
            self.sleep(1.0)
        step.detail = "the main panel with the multiplayer button did not show"

    def type_text(self, step: Step, field_pattern: str, text: str,
                  shot: Callable[[], None] | None = None) -> bool:
        """Tap a text field, type (``input text``: key events, which the soft keyboard or, where
        Unity edits in place, the field itself takes), and close with the enter key.
        ``shot`` (a screenshot, say) runs with the typed text still in the keyboard.

        True when the field took the focus and either the soft keyboard opened or Unity edits in
        place (Android reports a hardware keyboard, as the emulator always does); the mod's
        ``touch: text field ... focused`` line says which."""
        mark = self.log.mark()
        if not self.ui_tap(step, field_pattern, None):
            return False
        self.sleep(2.5)  # the keyboard slides in
        keyboard = "mInputShown=true" in self.device.shell("dumpsys input_method | grep -i mInputShown")
        focus = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            lines = [TEXT_FIELD.search(line) for line in self.log.poll()[mark:]]
            focus = next((m for m in reversed(lines) if m), None)
            if focus and (focus.group(2) == "open" or focus.group(4) == "True"):
                break
            self.sleep(1.0)
        step.evidence.append(f"soft keyboard shown (dumpsys input_method): {keyboard}")
        step.evidence.append(focus.group(0) if focus else "no text field focus reported")
        self.device.shell(f"input text {text}")
        self.sleep(2.0)
        if shot is not None:
            shot()
        self.device.shell("input keyevent KEYCODE_ENTER")
        self.sleep(2.0)
        shown_after = "mInputShown=true" in self.device.shell("dumpsys input_method | grep -i mInputShown")
        step.evidence.append(f"soft keyboard after enter: {shown_after}")
        return bool(focus) and (keyboard or focus.group(2) == "open" or focus.group(4) == "True")

    def field_text(self, timeout: float = 10) -> str | None:
        deadline = time.monotonic() + timeout
        while True:
            _, controls = ui_buttons(self.log.poll())
            for name, _, context in controls:
                found = re.search(r'field "([^"]*)"', context)
                if found:
                    return found.group(1)
            if time.monotonic() >= deadline:
                return None
            self.sleep(1.0)


def start_game(game, attempts: int = 3):
    """``devicetest.Game.start`` again when ``am start -W`` gave up waiting for the first frame
    (``Status: timeout``), which a loaded emulator does after an install or a data clear."""
    from .androidsdk import ToolError
    for attempt in range(attempts):
        try:
            return game.start()
        except ToolError as error:
            if "Status: timeout" not in str(error) or attempt == attempts - 1:
                raise
            time.sleep(10)


def new_game_patiently(client, wait: float = 600.0) -> dict:
    """``new_game``, and when the game gives up on its own 180 s limit while the level is still
    being built (a slow emulator after a data clear), wait for ``Playing`` through ``state``."""
    from .automation import AutomationError
    try:
        return client.new_game(timeout=240)
    except AutomationError as error:
        if "did not start within" not in str(error):
            raise
    deadline = time.monotonic() + wait
    state = client.state()
    while state.get("game_state") != "Playing" and time.monotonic() < deadline:
        time.sleep(5)
        state = client.state()
    return state


def _hash_pairs(host, client, host_role: str, client_role: str) -> dict:
    hosts = {e["seq"]: e["hash"] for e in host.events_named("hash") if e.get("role") == host_role}
    clients = {e["seq"]: e["hash"] for e in client.events_named("hash") if e.get("role") == client_role}
    common = sorted(set(hosts) & set(clients))
    return {"pairs": len(common), "matching": sum(1 for seq in common if hosts[seq] == clients[seq]),
            "sample": [[seq, hosts[seq], clients[seq]] for seq in common[:3]]}


def touch_coop(device: Device, *, out_dir: Path | None = None, say=print) -> dict:
    """Online co-op through the network panel, by touch and the soft keyboard on the device.

    A relay runs on this PC (``k2c.relaydev``) and the device reaches it over ``adb reverse``; a
    headless desktop-rig instance is the other player. The device's game is started and observed
    through its automation channel; everything in the panel is done by taps and typing:

    a. the device hosts (taps "allow joining"); its code is read from the screen; the rig joins;
    b. a wrong code typed on the device gives the message box, which closes by a tap;
    c. the rig hosts, with its debug console switched on and its campaign marked as cheated; the
       device types the code, taps connect, passes the appearance choice by touch; both sides
       report Connected, and their state hashes match; the device shows the host's console
       notices in the game's popup (screenshot ``coop-notice``) and in the network panel's status
       line (screenshot ``coop-net-status``).

    Clears the port's data on the device. Returns the same kind of report as ``touch_smoke``.
    """
    from . import rig as rig_module
    from .automation import AutomationError
    from .devicetest import Game
    from .relaydev import LocalRelay

    out_dir = Path(out_dir or Path(__file__).resolve().parents[1] / "work" / "reports" / f"touch-coop-{device.serial}")
    out_dir.mkdir(parents=True, exist_ok=True)
    panel = Panel(device)
    report_extra: dict = {"screenshots": []}
    with LocalRelay.start() as relay:
        device.adb("reverse", f"tcp:{relay.port}", f"tcp:{relay.port}")
        device.shell(f"setprop debug.k2c.relay {relay.url}")
        game = Game(device)
        game.enable()
        instance = rig = phone = None
        try:
            def setup(step: Step) -> None:
                nonlocal instance, rig, phone
                say(f"coop: relay {relay.url}; starting the device's game")
                game.kill()
                device.shell(f"pm clear {PORT_PACKAGE}")
                device.clear_log()
                phone = start_game(game)
                panel.client = phone
                # a fresh install builds its first level slowly on a loaded emulator
                started = new_game_patiently(phone)
                say("coop: starting the PC side (desktop rig, headless)")
                instance = rig_module.launch(rig_module.build_rig("macos"), "touch-coop", automation=True,
                                             extra_env={"K2C_PLAYER_NAME": "PC", "K2C_RELAY": relay.url})
                rig = instance.client(timeout=120)
                rig_started = rig.new_game()
                step.evidence.append({"relay": relay.url, "device": started.get("game_state"),
                                      "rig": rig_started.get("game_state")})
                step.ok = started.get("game_state") == "Playing" and rig_started.get("game_state") == "Playing"
                step.detail = f"device {started.get('game_state')}, rig {rig_started.get('game_state')}"

            ready = panel.run_step("setup_device_and_rig_play_single", setup)

            def screenshot(name: str, step: Step) -> None:
                path = out_dir / f"{name}.png"
                try:
                    device.screenshot(path)
                    step.evidence.append(f"screenshot {path}")
                    report_extra["screenshots"].append(str(path))
                except Exception as error:  # evidence only
                    step.evidence.append(f"screenshot failed: {error}")

            def network_panel(step: Step) -> None:
                mark = panel.log.mark()
                if not panel.ui_tap(step, r"^ui\.OnButtonOpenNetMenu$", None):
                    return
                toggle = panel.ui_control(r"^ui\.OnToggleNetworkingAllowed$", 30, mark)
                screenshot("network-panel", step)
                step.ok = toggle is not None
                step.detail = f"allow joining {toggle[2] if toggle else 'not reported'}"

            ok = ready and panel.run_step("menu_open_by_corner_tap", panel.open_menu)
            ok = ok and panel.run_step("network_panel_by_tap", network_panel)

            code = {}

            def host_by_toggle(step: Step) -> None:
                mark = panel.log.mark()
                if not panel.ui_tap(step, r"^ui\.OnToggleNetworkingAllowed$", None):
                    return
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and "code" not in code:
                    for line in panel.log.poll()[mark:]:
                        found = CODE_IN_FIELD.search(line)
                        if found:
                            code["code"] = found.group(1)
                    panel.sleep(1.0)
                screenshot("a-device-hosting", step)
                state = phone.net_state()
                step.evidence.append({k: state.get(k) for k in ("role", "state", "code")})
                step.ok = "code" in code and (state.get("code") or "").replace("-", "") == code["code"].replace("-", "")
                step.detail = f"code on screen {code.get('code')}, device session {state.get('state')} {state.get('code')}"

            def rig_joins(step: Step) -> None:
                joined = rig.join(relay.url, code["code"], wait=240, check=False)
                step.evidence.append({k: joined.get(k) for k in ("ok", "state", "error", "game_state")})
                deadline = time.monotonic() + 60
                state = phone.net_state()
                while state.get("state") != "Connected" and time.monotonic() < deadline:
                    time.sleep(2)
                    state = phone.net_state()
                rig_state = rig.net_state()
                phone.hash_stream(3)
                time.sleep(15)
                phone.hash_stream(0)
                time.sleep(3)
                pairs = _hash_pairs(phone, rig, "host", "client")
                step.evidence.append(pairs)
                screenshot("a-device-host-connected", step)
                step.ok = (state.get("state") == "Connected" and rig_state.get("state") == "Connected"
                           and pairs["pairs"] > 0 and pairs["matching"] == pairs["pairs"])
                step.detail = (f"device {state.get('state')} (host), rig {rig_state.get('state')} (client), "
                               f"{pairs['matching']}/{pairs['pairs']} hash pairs match")

            def panel_again(step: Step) -> bool:
                """The network panel on screen; the game closes the menu when a client connects."""
                if panel.ui_control(r"^ui\.OnToggleNetworkingAllowed$", 5):
                    return True
                step.evidence.append("network panel not on screen: open the menu and the panel again by tap")
                reopen = Step("reopen")
                panel.open_menu(reopen)
                step.evidence.extend(reopen.evidence)
                mark = panel.log.mark()
                return bool(reopen.ok and panel.ui_tap(step, r"^ui\.OnButtonOpenNetMenu$", None)
                            and panel.ui_control(r"^ui\.OnToggleNetworkingAllowed$", 30, mark))

            def stop_hosting(step: Step) -> None:
                if rig.net_state().get("state") not in ("Idle", "Failed"):
                    rig.leave()
                    time.sleep(5)
                if not panel_again(step) or not panel.ui_tap(step, r"^ui\.OnToggleNetworkingAllowed$", None):
                    return
                deadline = time.monotonic() + 60
                state = phone.net_state()
                while state.get("state") not in ("Idle", "Failed") and time.monotonic() < deadline:
                    time.sleep(2)
                    state = phone.net_state()
                step.ok = state.get("state") == "Idle"
                step.detail = f"device session {state.get('state')}"

            def wrong_code(step: Step) -> None:
                mark = panel.log.mark()
                focused = panel.type_text(step, r'field "', "ZZZZZZ", shot=lambda: screenshot("b-typing", step))
                if not focused:
                    step.detail = "the field did not take the focus for typing"
                typed = panel.field_text()
                step.evidence.append(f"field after typing: {typed!r}")
                if not panel.ui_tap(step, r"^ui\.OnButtonDirectConnect$", r"net panel: message: (.*)", react=60):
                    return
                message = panel.log.wait(r"net panel: message: (.*)", 1, mark)
                ok_button = panel.ui_control(r"dialog.*ok|^ui\.OnGenericDialogButtonOk$|\bok\b", 30, mark)
                screenshot("b-wrong-code-message", step)  # once its OK is reported: the box is drawn
                if ok_button is None:
                    step.detail = "no OK button reported for the message box"
                    return
                close_mark = panel.log.mark()
                panel.touch.tap_rect(ok_button[1])
                step.evidence.append(f"tapped {ok_button[0]} ({ok_button[2]})")
                # closed: a report made after the tap no longer lists the box's button
                gone = False
                deadline = time.monotonic() + 30
                while not gone and time.monotonic() < deadline:
                    panel.sleep(1.0)
                    index, controls = ui_buttons(panel.log.poll())
                    gone = index >= close_mark and not pick(controls, re.escape(ok_button[0]))
                step.ok = (focused and bool(message) and "no game with that code" in message.group(1) and gone
                           and typed in ("ZZZZZZ", "zzzzzz"))
                step.detail = f"message {message.group(1) if message else None!r}; box closed by tap: {gone}"

            notice: dict = {}

            def watch_notice() -> None:
                """Once connected: the first moment the device's game popup shows a console notice
                (screenshot), and the notice's text."""
                if notice.get("shot"):
                    return
                try:
                    state = phone.request("cheats", timeout=5)
                except Exception:  # the device's main thread is busy loading the host's world
                    return
                notice["last"] = {k: state.get(k) for k in ("notice_text", "notice_why", "notice_count", "notice_popup",
                                                            "notice_popup_visible", "net_status", "allowed",
                                                            "follows_host", "marked", "menu_shown")}
                if state.get("notice_popup_visible") and state.get("notice_count"):
                    # A burst while the popup is up: it slides in, stays, slides out.
                    shot = Step("notice")
                    notice["burst"] = []
                    for n in range(1, 7):
                        screenshot("coop-notice" if n == 1 else f"coop-notice-{n}", shot)
                        try:
                            seen = phone.request("cheats", timeout=5)
                        except Exception:
                            break
                        notice["burst"].append({"shot": n, "visible": seen.get("notice_popup_visible"),
                                                "text": seen.get("notice_text"), "count": seen.get("notice_count")})
                        if not seen.get("notice_popup_visible"):
                            break
                        time.sleep(0.8)
                    notice["shot"] = shot.evidence
                    notice["at_shot"] = dict(notice["last"])

            def join_by_code(step: Step) -> None:
                # A client that left goes back to its title screen; it continues its own campaign
                if rig.state().get("game_state") != "Playing":
                    continued = rig.request("continue_game", timeout=300, check=False)
                    step.evidence.append(f"rig continued its campaign: {continued.get('game_state')}")
                # The host has its debug console on and its campaign marked when the device joins.
                switched = rig.request("cheats", value=1, check=False)
                used = rig.request("cheat", text="coins 1", what="direct", check=False)
                step.evidence.append({"rig_console_on": switched.get("allowed"), "rig_marked": used.get("marked"),
                                      "rig_cheat": used.get("result")})
                hosted = rig.host(relay.url, wait=120)
                rig_code = hosted["code"]
                step.evidence.append(f"rig hosts with code {rig_code}")
                focused = panel.type_text(step, r'field "', rig_code.replace("-", ""), shot=lambda: screenshot("c-typing", step))
                if not focused:
                    step.detail = "the field did not take the focus for typing"
                typed = panel.field_text()
                step.evidence.append(f"field after typing: {typed!r}")
                mark = panel.log.mark()
                if not panel.ui_tap(step, r"^ui\.OnButtonDirectConnect$", r"net panel: joining", react=60):
                    return
                # The game leaves its own world and loads the host's; the second player picks
                # an appearance on the monarch screen (tap select), as on the first screens.
                chosen = False
                deadline = time.monotonic() + 300
                state: dict = {}
                while time.monotonic() < deadline:
                    try:
                        state = phone.net_state()
                        game_state = phone.state().get("game_state")
                    except AutomationError:  # the device's main thread is busy loading the host's world
                        game_state = None
                    if state.get("state") == "Connected":
                        watch_notice()
                    if state.get("state") == "Connected" and game_state in ("Playing", "NetworkClientPlaying"):
                        break
                    if not chosen and panel.log.wait(r"touch target select .*\(SkinSelect\)", 1, mark):
                        screenshot("c-device-appearance-choice", step)
                        select = targets(panel.log.lines[mark:]).get("select")
                        if select:
                            panel.touch.tap_rect(select)
                            step.evidence.append(f"tapped select on the monarch screen at {list(select)}")
                            chosen = True
                    time.sleep(2)
                deadline = time.monotonic() + 40
                while state.get("state") == "Connected" and not notice.get("shot") and time.monotonic() < deadline:
                    watch_notice()
                    time.sleep(0.5)
                rig_state = rig.net_state()
                rig.hash_stream(3)
                time.sleep(15)
                rig.hash_stream(0)
                time.sleep(3)
                pairs = _hash_pairs(rig, phone, "host", "client")
                step.evidence.append(pairs)
                screenshot("c-device-joined", step)
                step.ok = (focused and chosen and state.get("state") == "Connected" and rig_state.get("state") == "Connected"
                           and pairs["pairs"] > 0 and pairs["matching"] == pairs["pairs"])
                step.detail = (f"typed {typed!r}, appearance chosen by tap: {chosen}, device {state.get('state')} "
                               f"(client), rig {rig_state.get('state')} (host), {pairs['matching']}/{pairs['pairs']} hash pairs match")

            def console_notice(step: Step) -> None:
                last = notice.get("at_shot") or notice.get("last") or {}
                step.evidence.append({"at_screenshot": notice.get("at_shot"), "last_read": notice.get("last"),
                                      "burst": notice.get("burst")})
                step.evidence.extend(notice.get("shot") or [])
                text = last.get("notice_text") or ""
                try:
                    count = phone.request("cheats", timeout=10).get("notice_count")
                except Exception:
                    count = last.get("notice_count")
                # One notice at join that says both (the host's campaign is marked and its console on).
                step.ok = (bool(notice.get("shot")) and last.get("notice_why") == "join_marked_on"
                           and text == "MARKED AS CHEATED\nTHE DEBUG CONSOLE IS ON." and count == 1)
                step.detail = (f"popup seen {bool(notice.get('shot'))}; notice {text!r} ({last.get('notice_why')}), "
                               f"{count} notice(s) since the join")

            def two_notices(step: Step) -> None:
                """The host switches its console off and, 1.5 s later, on again: two notices within
                the popup's five seconds. The first shows, the second waits in the game's own queue
                and shows once the first has gone (screenshots coop-notice-first, -second)."""
                before = phone.request("cheats").get("notice_count") or 0
                rig.request("cheats", value=0, check=False)
                time.sleep(1.5)
                rig.request("cheats", value=1, check=False)
                seen: dict = {}
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline and "second" not in seen:
                    try:
                        state = phone.request("cheats", timeout=5)
                    except Exception:
                        time.sleep(0.5)
                        continue
                    shown = state.get("notice_popup_text") or ""
                    if "first" not in seen and "CONSOLE SWITCHED OFF" in shown:
                        seen["first"] = {"text": shown, "queued": state.get("notice_popup_queued"), "count": state.get("notice_count")}
                        screenshot("coop-notice-first", step)
                    elif "CONSOLE SWITCHED ON" in shown:
                        seen["second"] = {"text": shown, "queued": state.get("notice_popup_queued"), "count": state.get("notice_count")}
                        screenshot("coop-notice-second", step)
                    time.sleep(0.4)
                step.evidence.append(seen)
                first, second = seen.get("first") or {}, seen.get("second") or {}
                step.ok = bool(first) and bool(second) and (second.get("count") or 0) - before == 2
                step.detail = (f"first {first.get('text')!r} (queued behind it: {first.get('queued')}), "
                               f"second {second.get('text')!r}; {(second.get('count') or 0) - before} new notices")

            def console_status_line(step: Step) -> None:
                """The joiner's network panel (no allow-joining toggle there), opened by taps."""
                if not phone.request("net_ui").get("panel_open"):
                    reopen = Step("reopen")
                    if not phone.request("net_ui").get("menu_shown"):
                        panel.open_menu(reopen)
                        step.evidence.extend(reopen.evidence)
                    if not panel.ui_tap(step, r"^ui\.OnButtonOpenNetMenu$", None):
                        return
                deadline = time.monotonic() + 20
                ui = phone.request("net_ui")
                while not ui.get("panel_open") and time.monotonic() < deadline:
                    time.sleep(1)
                    ui = phone.request("net_ui")
                panel.sleep(1.5)
                screenshot("coop-net-status", step)
                state = phone.request("cheats")
                line = state.get("net_status") or ""
                step.evidence.append({"panel_open": ui.get("panel_open"), "panel_status": ui.get("status"), "net_status": line,
                                      "follows_host": state.get("follows_host"), "allowed": state.get("allowed"),
                                      "marked": state.get("marked")})
                shown = ui.get("status") or ""
                step.ok = bool(ui.get("panel_open")) and "CHEATED" in shown and "DEBUG CONSOLE ON" in shown
                step.detail = f"panel open {ui.get('panel_open')}, its status line {shown!r}"

            # A failed join in (a) does not stop (b) and (c): each needs only the panel, idle.
            hosted = ok and panel.run_step("a_device_hosts_by_toggle_tap", host_by_toggle)
            if hosted:
                panel.run_step("a_rig_joins_with_the_code_from_the_screen", rig_joins)
            idle = ok and (not hosted or panel.run_step("a_device_stops_hosting_by_toggle_tap", stop_hosting))
            if idle:
                panel.run_step("b_wrong_code_message_closes_by_tap", wrong_code)
                if panel.run_step("c_device_joins_by_typed_code", join_by_code) or notice.get("last"):
                    panel.run_step("c_device_shows_one_console_notice_at_join", console_notice)
                    panel.run_step("c_two_console_notices_close_together_both_show", two_notices)
                    panel.run_step("c_network_panel_status_shows_the_console", console_status_line)
        finally:
            for client in (rig, phone):
                if client is not None:
                    try:
                        client.quit()
                    except Exception:
                        pass
            if instance is not None:
                instance.wait(30)
                instance.kill()
            game.kill()
            game.disable()
            device.shell("setprop debug.k2c.relay ''")
            device.adb("reverse", "--remove", f"tcp:{relay.port}", check=False)
    report = panel.report()
    report.update(report_extra)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def background_save_check(device: Device, *, say=print) -> dict:
    """The save written when the app leaves the foreground, proven by a kill without goodbye.

    1. A new campaign (started through the automation channel), a day passes (the game saves at
       daybreak), then the monarch rides (the ``input`` command) so the world differs from that
       save. HOME; the log must say the save was written; ``am force-stop``; start again,
       continue: day and the monarch's position are the ones at the moment of pausing.
    2. The negative case: the game's own save is held as under way (``background_save
       hold_game_saves=1``, the state the game is in while its asynchronous save runs); the
       monarch rides again; HOME skips the save (logged), force-stop, start, continue: the
       position is the one of the previous save, the file is whole and loads.
    Clears the port's data on the device.
    """
    from .devicetest import Game

    smoke = Smoke(device)
    smoke.required_step = None
    game = Game(device)
    game.enable()
    saved: dict = {}

    def player(client) -> dict:
        return client.request("player")

    def pause_and_kill(step: Step, expect_result: str) -> re.Match | None:
        mark = smoke.log.mark()
        device.shell("input keyevent KEYCODE_HOME")
        line = smoke.expect(step, rf"save on pause: (written|unchanged|skipped|failed)", 30, mark, "save on pause")
        game.kill()  # am force-stop: no goodbye, as when Android kills a background app
        step.evidence.append("am force-stop right after the save line")
        if line is None:
            return None
        return SAVE_LINE.search(line.string)

    try:
        def start(step: Step) -> None:
            game.kill()
            device.shell(f"pm clear {PORT_PACKAGE}")
            device.clear_log()
            client = start_game(game)
            started = new_game_patiently(client)
            client.skip_time(26)  # past the first daybreak: the game's own save of day 2
            state = client.state()
            saved["dawn_x"] = player(client).get("x")
            client.request("input", move=1.0, gallop=True, seconds=5)
            time.sleep(6)
            saved["client"] = client
            saved["before"] = {**{k: client.state().get(k) for k in ("day", "clock", "game_state")}, **player(client)}
            step.evidence.append({"new_game": started.get("game_state"), "after_skip": state.get("day"),
                                  "x_after_daybreak_save": saved["dawn_x"], "before_pause": saved["before"]})
            step.ok = saved["before"]["game_state"] == "Playing" and abs(saved["before"]["x"] - saved["dawn_x"]) > 1
            step.detail = f"day {saved['before']['day']}, monarch rode {saved['dawn_x']} -> {saved['before']['x']}"

        def pause_save(step: Step) -> None:
            found = pause_and_kill(step, "written")
            if found is None:
                return
            saved["pause"] = {"result": found.group(2), "day": int(found.group(4) or -1),
                              "x": float(found.group(6)) if found.group(6) not in (None, "NaN") else None}
            step.ok = found.group(1) == "pause" and found.group(2) == "written"
            step.detail = f"{found.group(2)} ({found.group(3)}), day {saved['pause']['day']}, x {saved['pause']['x']}"

        def restart_continue(step: Step, expect_x_key: str) -> None:
            client = start_game(game)
            continued = client.request("continue_game", timeout=300, check=False)
            after = {**{k: client.state().get(k) for k in ("day", "clock", "game_state")}, **player(client)}
            saved["client"] = client
            step.evidence.append({"continued": continued.get("game_state"), "after": after})
            want = saved[expect_x_key]
            step.ok = (after.get("game_state") == "Playing" and after.get("day") == want["day"]
                       and want["x"] is not None and abs(after["x"] - want["x"]) < 0.25)
            step.detail = f"loaded day {after.get('day')} x {after.get('x')}; expected day {want['day']} x {want['x']}"

        def blocked(step: Step) -> None:
            client = saved["client"]
            held = client.request("background_save", hold_game_saves=1)
            client.request("input", move=-1.0, gallop=True, seconds=5)
            time.sleep(6)
            moved = player(client)
            step.evidence.append({"held": held, "moved_to": moved.get("x")})
            found = pause_and_kill(step, "skipped")
            if found is None:
                return
            step.ok = found.group(2) == "skipped" and "under way" in found.group(3) and abs(moved["x"] - saved["pause"]["x"]) > 1
            step.detail = f"{found.group(2)} ({found.group(3)}); monarch had ridden to x {moved.get('x')}"

        smoke.run_step("campaign_day2_monarch_rode_after_daybreak", start)
        if smoke.steps[-1].ok and smoke.run_step("home_writes_the_save", pause_save):
            smoke.run_step("killed_restarted_continues_where_paused", lambda s: restart_continue(s, "pause"))
            if smoke.steps[-1].ok and smoke.run_step("held_save_home_skips_the_save", blocked):
                smoke.run_step("killed_restarted_continues_from_the_previous_save", lambda s: restart_continue(s, "pause"))
    finally:
        game.kill()
        game.disable()
    return smoke.report()


MOD_TOGGLES = ("hud.coins", "hud.stamina")
HUD_SIZE = "hud.size"
HUD_SIZES = ("small", "medium", "large")


def size_row_visible(toggles: dict[str, int]) -> bool:
    """Whether the Mod page shows the number size entry for these toggle values."""
    return any(toggles.get(key) for key in MOD_TOGGLES)


def rects_overlap(a, b) -> bool:
    """Two [x, y, w, h] rectangles share an area (touching edges do not count)."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def hud_size_problems(sizes: list[dict]) -> list[str]:
    """What is wrong with ``mod_hud`` replies taken at the sizes Small, Medium, Large, in order.
    Each size draws its text at ``multiplier`` x game pixel screen pixels per text pixel, unless
    that would make two lines taller than a twelfth of the player's view: then smaller, in whole
    screen pixels (``text_scale``). Wrong: a text height that is not units x text_scale, a
    text_scale above the size's or capped while it would have fitted, a larger size drawing
    smaller than a smaller one, text over the pouch or outside the player's view."""
    problems = []
    scales = []
    for index, hud in enumerate(sizes):
        me = hud["players"][0]
        if not me.get("drawn"):
            problems.append(f"size {index}: nothing drawn")
            continue
        text, pouch, units = me["text_rect"], me["pouch_rect"], me["text_units"]
        view = me.get("view_rect") or [0, 0, *hud["screen"]]
        scale = hud.get("text_scale") or 0
        asked = round(hud["pixel"]) * (index + 1)
        if hud["multiplier"] != index + 1:
            problems.append(f"size {index}: multiplier {hud['multiplier']}")
        if abs(text[3] - units[1] * scale) > 1:
            problems.append(f"size {index}: text {text[3]} px high, expected {units[1]} x {scale}")
        if scale < 1 or scale > asked:
            problems.append(f"size {index}: text scale {scale}, the size asks for {asked}")
        lines = max(1, len((me.get("shown") or "").split("\n")))
        line_px = text[3] / lines
        if scale > 1 and 2 * line_px > view[3] / 12 + 1:
            problems.append(f"size {index}: two lines {2 * line_px:.0f} px, more than a twelfth of the view ({view[3]} px)")
        # (the rule measures a line with the font's line spacing, a little taller than drawn)
        if scale < asked and 2 * line_px * (scale + 1) / scale <= view[3] / 12 * 0.75:
            problems.append(f"size {index}: capped at {scale} though {scale + 1} would fit")
        if rects_overlap(text, pouch):
            problems.append(f"size {index}: text {text} over the pouch {pouch}")
        if (text[0] < view[0] - 0.5 or text[1] < view[1] - 0.5 or text[0] + text[2] > view[0] + view[2] + 0.5
                or text[1] + text[3] > view[1] + view[3] + 0.5):
            problems.append(f"size {index}: text {text} outside the player's view {view}")
        scales.append(scale)
    if any(later < earlier for earlier, later in zip(scales, scales[1:])):
        problems.append(f"text scales {scales} shrink as the size grows")
    return problems


def hud_expected_coins(player: dict) -> str:
    """The coin line the HUD shows for a player entry of ``mod_hud``: the number alone, or with
    gems "36 COINS  4 GEMS", so the two numbers cannot be read as one."""
    gems = player.get("gems") or 0
    return f"{player['coins']} COINS  {gems} GEMS" if gems > 0 else str(player["coins"])


def hud_percent(shown: str) -> int | None:
    """The stamina percentage in the HUD text, None when it shows none."""
    found = re.search(r"(\d+)%", shown or "")
    return int(found.group(1)) if found else None


def touch_mod_settings(device: Device, *, out_dir: Path | None = None, say=print) -> dict:
    """The Mod page of the options menu, by touch (docs/port/mod-settings.md).

    New campaign (automation), then by taps: the pause menu by its corner, OPTIONS, MOD; each
    toggle on, off and on again, each tap checked against the stored setting, the row's on/off and
    whether the number size entry shows; the zoom's right arrow; the number size's arrows; BACK;
    MOD again and the Android back key. Then, with both numbers on, the HUD text is compared
    with the game's values; the three number sizes are drawn at the smallest zoom step and their
    rectangles checked; and two zoom steps are set (automation) with the camera size, the render
    resolution and a corner tap checked at each. Screenshots: the page, the numbers, each number
    size, the two zoom steps. Clears the port's data on the device. Returns a ``touch_smoke``-style
    report.
    """
    from .devicetest import Game

    out_dir = Path(out_dir or Path(__file__).resolve().parents[1] / "work" / "reports" / f"touch-mod-{device.serial}")
    out_dir.mkdir(parents=True, exist_ok=True)
    panel = Panel(device)
    extra: dict = {"screenshots": []}
    game = Game(device)
    game.enable()
    phone = None

    def screenshot(name: str, step: Step) -> None:
        path = out_dir / f"{name}.png"
        try:
            device.screenshot(path)
            step.evidence.append(f"screenshot {path}")
            extra["screenshots"].append(str(path))
        except Exception as error:  # evidence only
            step.evidence.append(f"screenshot failed: {error}")

    def setting(key: str) -> int:
        return phone.request("mod_settings", action="get", key=key)["value"]

    try:
        def setup(step: Step) -> None:
            nonlocal phone
            game.kill()
            device.shell(f"pm clear {PORT_PACKAGE}")
            device.clear_log()
            phone = start_game(game)
            panel.client = phone
            started = new_game_patiently(phone)
            entries = {e["key"]: e for e in phone.request("mod_settings")["entries"]}
            step.evidence.append({"game": started.get("game_state"),
                                  "settings": {k: (e["value"], e["visible"]) for k, e in entries.items()}})
            step.ok = (started.get("game_state") == "Playing" and all(k in entries for k in MOD_TOGGLES + (HUD_SIZE,))
                       and all(e["value"] == e["default"] for e in entries.values())
                       and all(entries[k]["value"] == 0 for k in MOD_TOGGLES) and not entries[HUD_SIZE]["visible"])
            step.detail = f"game {started.get('game_state')}, {len(entries)} entries, all off: {step.ok}"

        def options(step: Step) -> None:
            mark = panel.log.mark()
            if not panel.ui_tap(step, r"^ui\.OnButtonOptions$", None):
                return
            button = panel.ui_control(r"^ui\.K2C_ModButton$", 30, mark)
            step.ok = button is not None
            step.detail = f"MOD button {list(button[1]) if button else 'not reported'}"

        def mod_page(step: Step) -> None:
            mark = panel.log.mark()
            if not panel.ui_tap(step, r"^ui\.K2C_ModButton$", r"mod page: opened"):
                return
            row = panel.ui_control(r"^ui\.K2C_Mod_hud\.coins$", 30, mark)
            panel.sleep(1.0)
            screenshot("mod-page", step)
            state = phone.request("mod_ui")
            step.evidence.append({"rows": state["rows"]})
            step.ok = row is not None and state["open"]
            step.detail = f"page open {state['open']}, rows {[r['label'] for r in state['rows'] if r['visible']]}"

        toggles = {key: 0 for key in MOD_TOGGLES}

        def flip(key: str, want: int):
            def action(step: Step) -> None:
                mark = panel.log.mark()
                if not panel.ui_tap(step, rf"^ui\.K2C_Mod_{re.escape(key)}$", rf"mod settings: {re.escape(key)} = {want}"):
                    return
                stored = setting(key)
                toggles[key] = stored
                control = panel.ui_control(rf"^ui\.K2C_Mod_{re.escape(key)}$", 15, mark + 1)
                shown = control[2] if control else ""
                size_row = {r["key"]: r for r in phone.request("mod_ui")["rows"]}.get(HUD_SIZE, {})
                want_size = size_row_visible(toggles)
                step.evidence.append({"stored": stored, "reported": shown, "size_row_visible": size_row.get("visible")})
                step.ok = stored == want and ((" on" in shown) == bool(want)) and size_row.get("visible") == want_size
                step.detail = (f"{key}: stored {stored}, row reports '{shown.strip()}', "
                               f"size entry shown {size_row.get('visible')} (want {want_size})")
            return action

        def zoom_arrow(step: Step) -> None:
            before = phone.request("mod_zoom")
            if len(before["steps"]) < 2:
                step.ok = True
                step.detail = f"one zoom step on this screen ({before['steps']}): the entry hides itself"
                return
            if not panel.ui_tap(step, r"^ui\.K2C_Mod_view\.zoom_Right$", r"mod settings: view\.zoom = 1"):
                return
            panel.sleep(1.0)
            after = phone.request("mod_zoom")
            step.evidence.append({k: after[k] for k in ("setting_text", "zoom", "steps", "orthographic_size")})
            step.ok = after["setting"] == 1 and after["zoom"] == after["steps"][0]
            step.detail = f"zoom {before['setting_text']} -> {after['setting_text']} (scale {after['zoom']}x)"

        def size_arrows(step: Step) -> None:
            seen = []
            # from the default, Small
            for arrow, want in (("Right", 1), ("Right", 2), ("Left", 1), ("Left", 0)):
                if not panel.ui_tap(step, rf"^ui\.K2C_Mod_hud\.size_{arrow}$", rf"mod settings: hud\.size = {want}"):
                    step.detail = f"after {seen}: " + (step.detail or "")
                    return
                stored = setting(HUD_SIZE)
                row = {r["key"]: r for r in phone.request("mod_ui")["rows"]}.get(HUD_SIZE, {})
                seen.append((arrow, stored, row.get("value")))
                if stored != want:
                    step.detail = f"{arrow} gave {stored}, expected {want}; {seen}"
                    return
                panel.sleep(0.5)
            step.evidence.append({"taps": seen})
            step.ok = [s[1] for s in seen] == [1, 2, 1, 0] and seen[-1][2].upper() == "SMALL"
            step.detail = "size by arrows: " + ", ".join(f"{a} -> {v} ({t})" for a, v, t in seen)

        def back(step: Step) -> None:
            if not panel.ui_tap(step, r"^ui\.HideOne$", r"mod page: closing"):
                return
            panel.sleep(1.0)
            state = phone.request("mod_ui")
            step.ok = not state["open"] and state["menu_shown"]
            step.detail = f"page open {state['open']}, menu shown {state['menu_shown']}"

        def back_key(step: Step) -> None:
            if not panel.ui_tap(step, r"^ui\.K2C_ModButton$", r"mod page: opened"):
                return
            panel.sleep(1.0)
            mark = panel.log.mark()
            panel.touch.back()
            if not panel.expect(step, r"mod page: closing", 15, mark, "page closing"):
                return
            panel.sleep(1.0)
            state = phone.request("mod_ui")
            step.ok = not state["open"] and state["menu_shown"]
            step.detail = f"after the back key: page open {state['open']}, menu shown {state['menu_shown']}"

        def numbers(step: Step) -> None:
            phone.request("mod_ui", action="close")
            phone.request("input", move=1.0, gallop=True, seconds=4)
            time.sleep(4.5)
            # the numbers show while the pouch does (it fades in when coins change hands)
            hud = phone.request("mod_hud", action="show_pouch")
            player = phone.request("player")
            me = hud["players"][0]
            lines = me["shown"].split("\n")
            percent = hud_percent(lines[1] if len(lines) > 1 else "")
            screenshot("hud-numbers", step)
            step.evidence.append({"hud": me, "player": player})
            step.ok = (me["drawn"] and lines[0] == hud_expected_coins(me) and me["coins"] == player["coins"]
                       and percent is not None and abs(percent - me["stamina_percent"]) <= 2)
            step.detail = (f"shown {me['shown']!r}; game coins {player['coins']} gems {me['gems']}, "
                           f"stamina {me['stamina']:.3f} tired {me['tired']}")

        def sizes(step: Step) -> None:
            phone.request("mod_ui", action="close")
            steps = phone.request("mod_zoom")["steps"]
            zoom = phone.request("mod_zoom", action="set", value=f"{steps[0]}x")
            replies = []
            for index, name in enumerate(HUD_SIZES):
                phone.request("mod_settings", action="set", key=HUD_SIZE, value=str(index))
                time.sleep(1.0)
                replies.append(phone.request("mod_hud", action="show_pouch"))
                screenshot(f"hud-size-{name}", step)
            phone.request("mod_settings", action="reset", key=HUD_SIZE)
            problems = hud_size_problems(replies)
            step.evidence.append({"zoom": zoom["zoom"], "sizes": [
                {k: hud.get(k) for k in ("size_text", "multiplier", "pixel", "text_scale", "font_size", "scale", "screen")}
                | {k: hud["players"][0].get(k) for k in ("shown", "text_rect", "pouch_rect", "text_units", "view_rect", "side")}
                for hud in replies]})
            step.ok = not problems
            step.detail = (f"zoom {zoom['zoom']}x, game pixel {replies[0]['pixel']}: "
                           + ", ".join(f"{h['size_text']} text {h['players'][0].get('text_rect')}" for h in replies)
                           + (f"; problems: {problems}" if problems else ""))

        def zoom_steps(step: Step) -> None:
            start = phone.request("mod_zoom")
            steps = start["steps"]
            picked = [steps[0], steps[-1]] if len(steps) > 1 else steps
            rows = []
            for value in picked:
                reply = phone.request("mod_zoom", action="set", value=f"{value}x")
                time.sleep(1.5)
                screenshot(f"zoom-{value}x", step)
                mark = panel.log.mark()
                corner = int(panel.info.get("corner") or 312)
                panel.touch.tap_px(corner // 2, corner // 2)
                opened = panel.log.wait(r"touch: menu open", 20, after=mark) is not None
                phone.request("mod_ui", action="close")
                rows.append({"zoom": reply["zoom"], "ortho": reply["orthographic_size"],
                             "expected_ortho": round(reply["screen_height"] / 32 / 2 / max(1, reply["zoom"]), 4),
                             "screen": [reply["screen_width"], reply["screen_height"]],
                             "native": [reply["native_width"], reply["native_height"]],
                             "native_scale": round(reply["native_width"] / max(1, reply["screen_width"]), 4),
                             "corner_tap_opens_menu": opened})
            step.evidence.append({"steps": steps, "rows": rows})
            same_render = len({tuple(r["screen"]) for r in rows}) == 1
            step.ok = (all(r["zoom"] == v for r, v in zip(rows, picked))
                       and all(abs(r["ortho"] - r["expected_ortho"]) < 1e-3 for r in rows)
                       and same_render and all(r["corner_tap_opens_menu"] for r in rows))
            step.detail = (f"steps {steps}; " + ", ".join(f"{r['zoom']}x ortho {r['ortho']} screen {r['screen'][0]}x{r['screen'][1]} "
                                                          f"native scale {r['native_scale']} corner tap {r['corner_tap_opens_menu']}"
                                                          for r in rows))

        ok = panel.run_step("setup_new_campaign_all_off", setup)
        ok = ok and panel.run_step("menu_open_by_corner_tap", panel.open_menu)
        ok = ok and panel.run_step("options_by_tap_shows_mod_button", options)
        ok = ok and panel.run_step("mod_page_by_tap", mod_page)
        if ok:
            for key in MOD_TOGGLES:
                for want in (1, 0, 1):
                    panel.run_step(f"tap_{key}_to_{'on' if want else 'off'}", flip(key, want))
            panel.run_step("zoom_right_arrow_by_tap", zoom_arrow)
            panel.run_step("number_size_arrows_by_tap", size_arrows)
            panel.run_step("back_by_tap_closes_the_page", back)
            panel.run_step("back_key_closes_the_page", back_key)
            panel.run_step("hud_numbers_match_the_game", numbers)
            panel.run_step("number_sizes_drawn_and_placed", sizes)
            panel.run_step("zoom_steps_camera_and_touch", zoom_steps)
    finally:
        if phone is not None:
            try:
                phone.quit()
            except Exception:
                pass
        game.kill()
        game.disable()
    report = panel.report()
    report.update(extra)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


# ---- the debug console by touch ------------------------------------------------------------

CONSOLE_KEY = "debug.console"
CONSOLE_DUMP = re.compile(
    r"^(?P<label>.*?): (?P<name>.*?) \[(?P<state>shown|hidden)\]"
    r"(?: screen=\((?P<x0>-?\d+),(?P<y0>-?\d+)\)-\((?P<x1>-?\d+),(?P<y1>-?\d+)\))?"
    r"(?: text=\"(?P<text>.*?)\" label_w=(?P<label_w>-?\d+) box_w=(?P<box_w>-?\d+) font=(?P<font>\d+)"
    r"(?P<bestfit> bestfit)? overflow=(?P<overflow>\w+))?"
    r"(?: nav=(?P<nav>\w+) up=(?P<up>\S+) down=(?P<down>\S+))?"
    r"(?: want=\((?P<want_w>-?\d+),(?P<want_h>-?\d+)\) fits=(?P<fits>\w+)(?: missing=\"(?P<missing>.*?)\")?)?"
    r"(?: label_offset_y=(?P<offset>-?[\d.]+))?")
IME_FRAME = re.compile(r"\b(?:mFrame|frame|mShownFrame|mGivenContentInsets)=\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


def console_dump_rows(lines: Iterable[str]) -> list[dict]:
    """The ``cheat_console dump`` lines as dicts: ``label`` (button, sibling <name>, mark, panel,
    output, field, run, close), ``name``, ``shown``, ``rect`` [x0, y0, x1, y1] (Unity screen
    pixels, origin bottom left) and, for objects with a text, ``text``, ``label_w``, ``box_w``,
    ``font``, ``bestfit``, ``overflow``; ``fits`` (yes, no, clipped), ``want`` [w, h] and ``missing``
    (letters the font lacks) where the mod measured the text; ``label_offset_y`` for a label in a button."""
    rows = []
    for line in lines:
        found = CONSOLE_DUMP.match(line.strip())
        if not found:
            continue
        row = {"label": found["label"].strip(), "name": found["name"], "shown": found["state"] == "shown"}
        if found["x0"] is not None:
            row["rect"] = [int(found[k]) for k in ("x0", "y0", "x1", "y1")]
        if found["text"] is not None:
            row.update(text=found["text"], label_w=int(found["label_w"]), box_w=int(found["box_w"]),
                       font=int(found["font"]), bestfit=bool(found["bestfit"]), overflow=found["overflow"])
        if found["nav"] is not None:
            row.update(nav=found["nav"], up=found["up"], down=found["down"])
        if found["fits"] is not None:
            row.update(fits=found["fits"], want=[int(found["want_w"]), int(found["want_h"])], missing=found["missing"] or "")
        if found["offset"] is not None:
            row["label_offset_y"] = float(found["offset"])
        rows.append(row)
    return rows


def console_dump_column(lines: Iterable[str]) -> dict:
    """The ``column:`` line of a ``cheat_console dump`` (the main page's layout group) as a dict of
    its ``key=value`` fields (``screen`` is the column's rectangle), and ``screen_size`` [width,
    height] from the ``screen:`` line."""
    column: dict = {}
    for line in lines:
        if line.startswith("screen: "):
            width, _, height = line[len("screen: "):].partition("x")
            column["screen_size"] = [int(width), int(height)]
        elif line.startswith("column: "):
            column["name"] = line[len("column: "):].split(" ", 1)[0]
            column.update(re.findall(r"(\w+)=(\S+)", line))
    return column


def _overlap(a, b) -> bool:
    """Two [x0, y0, x1, y1] rectangles share an area (touching edges do not count)."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _column_buttons(rows: list[dict]) -> list[dict]:
    """The main page's shown buttons (the game's and DEBUG CONSOLE), top to bottom."""
    shown = [r for r in rows if (r["label"] == "button" or r["label"].startswith("sibling")) and r["shown"] and "rect" in r]
    return sorted(shown, key=lambda r: -r["rect"][1])


def console_button_problems(rows: list[dict], width: int, height: int, *, before: list[dict] | None = None,
                            after: list[dict] | None = None, tolerance: int = 2) -> list[str]:
    """What is wrong with the pause menu's DEBUG CONSOLE button in a ``cheat_console dump``: not
    shown, outside the screen (``width`` x ``height``, Unity screen pixels), a label wider than its
    box, or a label drawn smaller or differently from the neighbouring buttons'; and in the main
    page's column: any shown button outside the screen, over another one, over the difficulty
    line, the version line or any other control shown with the page (the ``other`` rows: the
    shield, the map, the banner and its arrows, a close button where there is one).

    With ``before`` (a dump of the same page with the button not shown): each game button must be
    exactly one slot (the distance between its two lowest buttons then) higher than it was, DEBUG
    CONSOLE where the lowest one was, and every game button's gamepad links (up, down) the same,
    except that the lowest game button's "down" leads to DEBUG CONSOLE and its "up" leads back.
    With ``after`` (a dump once the button is gone again): every game button back where it was in
    ``before``, links the same. Positions within ``tolerance`` pixels (the dump rounds)."""
    button = next((r for r in rows if r["label"] == "button"), None)
    if button is None or not button["shown"] or "rect" not in button:
        return ["the DEBUG CONSOLE button is not shown"]
    problems = []
    siblings = [r for r in rows if r["label"].startswith("sibling") and r["shown"] and "rect" in r]
    if "label_w" in button:
        if button["label_w"] > button["box_w"] + 1:
            problems.append(f"label {button['text']!r} is {button['label_w']} wide in a {button['box_w']} box")
        fonts = sorted({s["font"] for s in siblings if "font" in s})
        if fonts and button["font"] not in fonts:
            problems.append(f"label font {button['font']}, the other buttons {fonts}")
        if button["bestfit"] and not any(s.get("bestfit") for s in siblings):
            problems.append("the label may shrink to fit (best fit) where the other buttons' do not")
    else:
        problems.append("the button has no text")

    column = _column_buttons(rows)
    keep_clear = [r for r in rows if (r["label"] in ("difficulty", "version") or r["label"].startswith("other"))
                  and r["shown"] and "rect" in r]
    for index, item in enumerate(column):
        x0, y0, x1, y1 = item["rect"]
        if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
            problems.append(f"{item['name']} {item['rect']} outside the screen {width}x{height}")
        for other in column[index + 1:]:
            if _overlap(item["rect"], other["rect"]):
                problems.append(f"{item['name']} {item['rect']} over {other['name']} {other['rect']}")
        for other in keep_clear:
            if _overlap(item["rect"], other["rect"]):
                problems.append(f"{item['name']} {item['rect']} over {other['label']} {other['name']} {other['rect']}")

    def near(a, b) -> bool:
        return all(abs(p - q) <= tolerance for p, q in zip(a, b))

    def game_buttons(dump: list[dict]) -> dict[str, dict]:
        return {r["name"]: r for r in _column_buttons(dump) if r["label"] != "button"}

    if before is not None:
        home = game_buttons(before)
        if any(r["label"] == "button" and r["shown"] for r in before):
            problems.append("the 'before' dump shows the DEBUG CONSOLE button")
        lowest = sorted(home.values(), key=lambda r: r["rect"][1])
        if len(lowest) < 2:
            problems.append("fewer than two game buttons in the 'before' dump")
        else:
            slot = lowest[1]["rect"][1] - lowest[0]["rect"][1]
            if not near(button["rect"], lowest[0]["rect"]):
                problems.append(f"DEBUG CONSOLE {button['rect']} not where {lowest[0]['name']} was {lowest[0]['rect']}")
            for name, item in game_buttons(rows).items():
                if name not in home:
                    problems.append(f"{name} is shown now but was not before")
                    continue
                want = [home[name]["rect"][0], home[name]["rect"][1] + slot, home[name]["rect"][2], home[name]["rect"][3] + slot]
                if not near(item["rect"], want):
                    problems.append(f"{name} {item['rect']}, one slot ({slot}) up from {home[name]['rect']} is {want}")
                # Links as before, but for the lowest game button: its "down" now leads to DEBUG CONSOLE.
                linked = name == lowest[0]["name"]
                want_links = (home[name].get("up"), button["name"].replace(" ", "_") if linked else home[name].get("down"))
                if (item.get("up"), item.get("down")) != want_links:
                    problems.append(f"{name} links up/down {item.get('up')}/{item.get('down')}, "
                                    + ("under it is DEBUG CONSOLE, so " if linked else "before ")
                                    + f"{want_links[0]}/{want_links[1]}")
            above = lowest[0]["name"].replace(" ", "_")
            if button.get("up") != above:
                problems.append(f"DEBUG CONSOLE's up link is {button.get('up')}, not {above}: "
                                "a gamepad or the arrow keys cannot move between them")
            missing = set(home) - set(game_buttons(rows))
            if missing:
                problems.append(f"game buttons gone with the console button: {sorted(missing)}")
    if after is not None and before is not None:
        home, back = game_buttons(before), game_buttons(after)
        if any(r["label"] == "button" and r["shown"] for r in after):
            problems.append("the DEBUG CONSOLE button still shows after the switch went off")
        if set(home) != set(back):
            problems.append(f"game buttons after {sorted(back)} differ from before {sorted(home)}")
        for name in set(home) & set(back):
            if not near(back[name]["rect"], home[name]["rect"]):
                problems.append(f"{name} {back[name]['rect']} not back at {home[name]['rect']}")
            if (back[name].get("up"), back[name].get("down")) != (home[name].get("up"), home[name].get("down")):
                problems.append(f"{name} links changed after the switch went off")
    return problems


def ime_state(device: Device) -> dict:
    """Whether Android shows the on-screen keyboard now, and its window's frame (display pixels)."""
    methods = device.shell("dumpsys input_method")
    shown = bool(re.search(r"\b(mInputShown|mIsInputViewShown|isInputViewShown)=true", methods))
    frame = None
    if shown:
        windows = device.shell("dumpsys window InputMethod")
        for found in IME_FRAME.finditer(windows):
            x0, y0, x1, y1 = (int(v) for v in found.groups())
            if x1 > x0 and y1 > y0:
                frame = [x0, y0, x1, y1]
                break
    return {"shown": shown, "frame": frame}


def covered_by(rect: tuple[int, int, int, int] | None, frame: list[int] | None) -> bool | None:
    """Whether a reported control ([x, y, w, h], display pixels) lies under the keyboard's frame
    ([x0, y0, x1, y1]); None when either is unknown."""
    if not rect or not frame:
        return None
    x, y, w, h = rect
    return _overlap([x, y, x + w, y + h], frame)


def touch_debug_console(device: Device, *, out_dir: Path | None = None, say=print) -> dict:
    """The debug console by touch (docs/port/debug-console.md).

    New campaign (automation), then by taps: the pause menu by its corner, OPTIONS, MOD; the
    "Debug console" row is there and off; a tap turns it on (checked against the policy); BACK,
    BACK to the pause menu's main page. The DEBUG CONSOLE button's rectangle and label are checked
    against the other buttons; a tap opens the sheet; a tap on the field (the on-screen keyboard's
    state is read from Android); ``coins 5`` is typed and run with the keyboard's done key, then
    typed again and run with the RUN button: each must add exactly 5 coins once and show the
    answer, and the campaign becomes marked. CLOSE by tap and the Android back key each close only
    the sheet; the pause menu shows CHEATED; the switch goes off on the Mod page by tap, the button
    goes, the mark stays. The main page's column is dumped before the switch, with the button and
    after it: with the button it must be one slot higher, DEBUG CONSOLE where the game's last
    button was, nothing over the difficulty line, the version line or another control, gamepad
    links unchanged; after it, back in place (``console_button_problems``). Screenshots:
    console-no-button, console-button, console-open, console-keyboard, console-run,
    console-marked, console-switched-off. Clears the port's data at its start.
    Returns a ``touch_smoke``-style report; ``console`` holds what was measured (keyboard,
    coins, rectangles).
    """
    from .devicetest import Game

    out_dir = Path(out_dir or Path(__file__).resolve().parents[1] / "work" / "reports" / f"touch-console-{device.serial}")
    out_dir.mkdir(parents=True, exist_ok=True)
    panel = Panel(device)
    extra: dict = {"screenshots": [], "console": {}}
    found = extra["console"]
    game = Game(device)
    game.enable()
    phone = None

    def screenshot(name: str, step: Step) -> None:
        path = out_dir / f"{name}.png"
        try:
            device.screenshot(path)
            step.evidence.append(f"screenshot {path}")
            extra["screenshots"].append(str(path))
        except Exception as error:  # evidence only
            step.evidence.append(f"screenshot failed: {error}")

    def cheats() -> dict:
        return phone.request("cheats")

    def dump() -> list[dict]:
        return console_dump_rows(phone.request("cheat_console", action="dump").get("dump") or [])

    def row(key: str) -> dict:
        return {r["key"]: r for r in phone.request("mod_ui")["rows"]}.get(key, {})

    def depth() -> int | None:
        """The pause menu's depth (0: its main page; options 1, the Mod page 2)."""
        lines = phone.request("mod_ui", action="dump").get("dump") or []
        found = re.search(r"depth=(-?\d+)", lines[0] if lines else "")
        return int(found.group(1)) if found else None

    main_depth: dict = {}
    column: dict = {}  # the main page's dumps: before the switch, with the button, after

    def to_main_page(step: Step) -> bool:
        """BACK by tap until the menu is back at the depth of its main page. (The main page's
        buttons stay in the ui reports under the options panel, so the reports cannot tell.)"""
        for _ in range(4):
            now = depth()
            if now is not None and now <= main_depth.get("value", 0):
                panel.sleep(1.0)
                return True
            mark = panel.log.mark()
            if not panel.ui_tap(step, r"^ui\.HideOne$", None, after=0):
                return False
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and depth() == now:
                panel.sleep(0.5)
            panel.ui_control(r".", 10, mark + 1)
            panel.sleep(1.0)
        now = depth()
        return now is not None and now <= main_depth.get("value", 0)

    def to_mod_page(step: Step) -> bool:
        if not panel.ui_tap(step, r"^ui\.OnButtonOptions$", None):
            return False
        mark = panel.log.mark()
        if not panel.ui_control(r"^ui\.K2C_ModButton$", 30):
            step.detail = "no MOD button after OPTIONS"
            return False
        # The console's row is low on the page: scrolled to when the page does not show it yet.
        return bool(panel.ui_tap(step, r"^ui\.K2C_ModButton$", r"mod page: opened", after=0)) and \
            panel.mod_row(step, CONSOLE_KEY, timeout=30, after=mark) is not None

    try:
        def setup(step: Step) -> None:
            nonlocal phone
            game.kill()
            device.shell(f"pm clear {PORT_PACKAGE}")
            device.clear_log()
            phone = start_game(game)
            panel.client = phone
            started = new_game_patiently(phone)
            state = cheats()
            step.evidence.append({k: state.get(k) for k in ("allowed", "can_set", "marked", "console_ready", "p1_coins")})
            step.ok = started.get("game_state") == "Playing" and not state["allowed"] and not state["marked"]
            step.detail = f"game {started.get('game_state')}, console allowed {state['allowed']}, marked {state['marked']}"

        def switch_on(step: Step) -> None:
            if not to_mod_page(step):
                return
            before = row(CONSOLE_KEY)
            panel.sleep(1.0)
            screenshot("console-mod-page", step)
            if not panel.ui_tap(step, rf"^ui\.K2C_Mod_{re.escape(CONSOLE_KEY)}$",
                                rf"mod settings: {re.escape(CONSOLE_KEY)} asked 1, now 1"):
                return
            panel.sleep(1.0)
            after = row(CONSOLE_KEY)
            state = cheats()
            step.evidence.append({"row_before": before, "row_after": after, "allowed": state["allowed"]})
            step.ok = (before.get("visible") and before.get("kind") == "live_toggle" and before.get("value") == "OFF"
                       and state["allowed"] and after.get("value") == "ON" and after.get("toggle_on"))
            step.detail = (f"row before {before.get('label')!r} {before.get('value')}, after {after.get('value')}; "
                           f"policy allowed {state['allowed']}")

        def back_to_main(step: Step) -> None:
            back = to_main_page(step)
            state = cheats()
            page = phone.request("mod_ui")
            step.evidence.append({"depth": depth(), "main_depth": main_depth.get("value"), "mod_page_open": page["open"],
                                  **{k: state.get(k) for k in ("menu_shown", "console_button")}})
            step.ok = back and state["menu_shown"] and not page["open"] and state["console_button"]
            step.detail = (f"menu depth {depth()} (main page {main_depth.get('value')}), Mod page open {page['open']}, "
                           f"console button {state['console_button']}")

        def page_before(step: Step) -> None:
            """The main page as the game lays it out, before the switch: the column's rectangles
            and gamepad links to compare with (screenshot console-no-button)."""
            panel.sleep(1.5)
            raw = phone.request("cheat_console", action="dump").get("dump") or []
            rows = console_dump_rows(raw)
            column["before"] = rows
            column["layout_before"] = console_dump_column(raw)
            screenshot("console-no-button", step)
            shown = [r["name"] for r in _column_buttons(rows)]
            # The same open menu offers no cloud-save login and no user panel (docs/port/patches.md).
            offline = phone.request("offline_menu", check=False)
            dead = [k for k in ("cloud_saves_enabled", "cloud_panel_shown", "login_shown", "user_panel_shown",
                                "google_play_shown", "restore_purchases_shown", "promo_popup_shown") if offline.get(k)]
            found["offline_menu"] = offline
            step.evidence.append({"column": column["layout_before"], "buttons": shown, "offline_menu": offline})
            step.ok = len(shown) >= 2 and not any(r["label"] == "button" and r["shown"] for r in rows) and not dead
            step.detail = f"main page buttons {shown}" + (f"; shown: {dead}" if dead else "; no cloud-save login, no user panel")

        def button(step: Step) -> None:
            control = panel.ui_control(r"^ui\.K2C_Cheats_Button$", 20)
            raw = phone.request("cheat_console", action="dump").get("dump") or []
            rows = console_dump_rows(raw)
            column["on"] = rows
            column["layout_on"] = console_dump_column(raw)
            zoom = phone.request("mod_zoom")
            width, height = zoom["screen_width"], zoom["screen_height"]
            problems = console_button_problems(rows, width, height, before=column.get("before"))
            _, controls = ui_buttons(panel.log.lines)
            screen_problems = []
            if control:
                x, y, w, h = control[1]
                if x < 0 or y < 0 or x + w > panel.touch.width or y + h > panel.touch.height:
                    screen_problems.append(f"tap rectangle {list(control[1])} outside the display")
            screenshot("console-button", step)
            found["button"] = {"dump": [r for r in rows if r["label"] == "button" or r["label"].startswith("sibling")],
                               "tap_rect": list(control[1]) if control else None, "screen": [width, height],
                               "column": column["layout_on"], "problems": problems}
            step.evidence.append({"problems": problems + screen_problems, "reported": {n: list(r) for n, r, _ in controls}})
            step.ok = control is not None and not problems and not screen_problems
            mine = next((r for r in rows if r["label"] == "button"), {})
            step.detail = (f"button {mine.get('rect')} label {mine.get('text')!r} {mine.get('label_w')}/{mine.get('box_w')} px "
                           f"font {mine.get('font')}; tap rect {list(control[1]) if control else None}"
                           + (f"; problems: {problems + screen_problems}" if problems or screen_problems else ""))

        def open_sheet(step: Step) -> None:
            if not panel.ui_tap(step, r"^ui\.K2C_Cheats_Button$", r"cheat console: opened"):
                return
            panel.sleep(2.0)
            state = cheats()
            keyboard = ime_state(device)
            found["keyboard_at_open"] = keyboard
            screenshot("console-open", step)
            rows = {r["label"]: r for r in dump()}
            step.evidence.append({"console_open": state["console_open"], "menu_shown": state["menu_shown"],
                                  "keyboard": keyboard, "lines": state.get("console_lines"),
                                  "rects": {k: rows[k].get("rect") for k in ("panel", "output", "field", "run", "close") if k in rows}})
            step.ok = state["console_open"] and all(rows.get(k, {}).get("shown") for k in ("field", "run", "close"))
            step.detail = f"sheet open {state['console_open']}, keyboard shown {keyboard['shown']}"

        def field_focus(step: Step) -> bool:
            """Tap the field; what Android and Unity say about the keyboard."""
            mark = panel.log.mark()
            if not panel.ui_tap(step, r"^ui\.K2C_Console_Field$", None):
                return False
            panel.sleep(2.5)
            focus = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and focus is None:
                focus = next((m for m in reversed([TEXT_FIELD.search(l) for l in panel.log.poll()[mark:]]) if m), None)
                if focus is None:
                    focus = next((m for m in reversed([TEXT_FIELD.search(l) for l in panel.log.poll()]) if m), None)
                if focus is None:
                    panel.sleep(1.0)
            keyboard = ime_state(device)
            field = panel.ui_control(r"^ui\.K2C_Console_Field$", 5)
            record = {"android_keyboard": keyboard, "unity": focus.group(0) if focus else None,
                      "field_rect": list(field[1]) if field else None,
                      "field_covered": covered_by(field[1] if field else None, keyboard["frame"])}
            step.evidence.append(record)
            found.setdefault("field_focus", []).append(record)
            return focus is not None

        def type_line(step: Step, text: str) -> None:
            device.shell("input text " + text.replace(" ", "%s"))
            panel.sleep(1.5)

        def ran_once(step: Step, before: dict, how: str) -> None:
            deadline = time.monotonic() + 15
            state = cheats()
            while state["console_results"] <= before["console_results"] and time.monotonic() < deadline:
                panel.sleep(1.0)
                state = cheats()
            panel.sleep(2.0)  # a second run would show up by now
            state = cheats()
            new_lines = (state.get("console_lines") or [])[len(before.get("console_lines") or []):] \
                if len(state.get("console_lines") or []) > len(before.get("console_lines") or []) else state.get("console_lines") or []
            commands = [l for l in new_lines if l.startswith("> ")]
            answers = [l for l in new_lines if l and not l.startswith("> ")]
            output = next((r for r in dump() if r["label"] == "output"), {})
            gained = state["p1_coins"] - before["p1_coins"]
            found[how] = {"coins_before": before["p1_coins"], "coins_after": state["p1_coins"], "results":
                          state["console_results"] - before["console_results"], "commands": commands, "answers": answers,
                          "marked": state["marked"], "keyboard_after": ime_state(device)}
            step.evidence.append(found[how])
            shown = bool(answers) and answers[-1].replace("\\n", " ")[:20] in (output.get("text") or "").replace("\\n", " ")
            step.ok = (gained == 5 and state["console_results"] - before["console_results"] == 1 and len(commands) == 1
                       and bool(answers) and state["marked"] and shown and state["console_open"])
            step.detail = (f"{how}: coins {before['p1_coins']} -> {state['p1_coins']}, {len(commands)} line(s) run, "
                           f"answer {answers[-1] if answers else None!r} shown {shown}, marked {state['marked']}")

        def run_by_done_key(step: Step) -> None:
            before = cheats()
            if not field_focus(step):
                step.detail = "the field did not report the focus"
            type_line(step, "coins 5")
            keyboard = ime_state(device)
            field = panel.ui_control(r"^ui\.K2C_Console_Field$", 3)
            found["typing"] = {"keyboard": keyboard, "field_rect": list(field[1]) if field else None,
                               "field_covered": covered_by(field[1] if field else None, keyboard["frame"])}
            screenshot("console-keyboard", step)
            device.shell("input keyevent 66")
            ran_once(step, before, "done_key")

        def run_by_button(step: Step) -> None:
            before = cheats()
            field_focus(step)
            type_line(step, "coins 5")
            keyboard = ime_state(device)
            run = panel.ui_control(r"^ui\.K2C_Console_Run$", 5)
            under = covered_by(run[1] if run else None, keyboard["frame"])
            found["run_button"] = {"keyboard": keyboard, "run_rect": list(run[1]) if run else None, "run_covered": under}
            if not panel.ui_tap(step, r"^ui\.K2C_Console_Run$", None):
                return
            panel.sleep(1.0)
            screenshot("console-run", step)
            ran_once(step, before, "run_button")
            if not step.ok and keyboard["shown"]:
                step.detail += f"; keyboard was up (RUN under it: {under})"

        def close_by_tap(step: Step) -> None:
            if ime_state(device)["shown"]:
                device.shell("input keyevent 4")  # a player hides the keyboard first
                panel.sleep(1.5)
            if not panel.ui_tap(step, r"^ui\.K2C_Console_Close$", r"cheat console: closed"):
                return
            panel.sleep(1.5)
            state = cheats()
            step.evidence.append({k: state.get(k) for k in ("console_open", "menu_shown", "console_button")})
            step.ok = not state["console_open"] and state["menu_shown"]
            step.detail = f"sheet open {state['console_open']}, menu shown {state['menu_shown']}"

        def back_key(step: Step) -> None:
            if not panel.ui_tap(step, r"^ui\.K2C_Cheats_Button$", r"cheat console: opened"):
                return
            panel.sleep(2.0)
            presses = []
            for _ in range(2):
                keyboard = ime_state(device)["shown"]
                mark = panel.log.mark()
                panel.touch.back()
                panel.sleep(2.0)
                state = cheats()
                presses.append({"keyboard_before": keyboard, "console_open": state["console_open"],
                                "menu_shown": state["menu_shown"], "log": [l for l in panel.log.poll()[mark:]
                                                                          if "back key" in l or "cheat console" in l]})
                if not state["console_open"]:
                    break
            found["back_key"] = presses
            step.evidence.append(presses)
            focused = device.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
            in_front = PORT_PACKAGE in focused
            state = cheats()
            panel.sleep(1.0)
            screenshot("console-marked", step)
            mark = next((r for r in dump() if r["label"] == "mark"), {})
            zoom = phone.request("mod_zoom")
            width, height = zoom["screen_width"], zoom["screen_height"]
            rect = mark.get("rect") or [0, 0, 0, 0]
            mark_fits = (mark.get("shown") and 0 <= rect[0] and 0 <= rect[1] and rect[2] <= width and rect[3] <= height
                         and mark.get("label_w", 0) <= mark.get("box_w", 0) + 1)
            found["mark"] = mark
            step.evidence.append({"focus": focused.strip(), "mark_label": state["mark_label"], "mark": mark})
            step.ok = (not state["console_open"] and state["menu_shown"] and in_front and state["mark_label"]
                       and state["marked"] and bool(mark_fits))
            step.detail = (f"back presses {len(presses)} (keyboard up before the first: {presses[0]['keyboard_before']}); "
                           f"sheet open {state['console_open']}, menu shown {state['menu_shown']}, app in front {in_front}, "
                           f"CHEATED shown {state['mark_label']} at {mark.get('rect')} ({mark.get('label_w')}/{mark.get('box_w')} px)")

        def switch_off(step: Step) -> None:
            if not to_mod_page(step):
                return
            if not panel.ui_tap(step, rf"^ui\.K2C_Mod_{re.escape(CONSOLE_KEY)}$",
                                rf"mod settings: {re.escape(CONSOLE_KEY)} asked 0, now 0"):
                return
            panel.sleep(1.0)
            after = row(CONSOLE_KEY)
            if not to_main_page(step):
                return
            panel.sleep(1.5)
            state = cheats()
            control = panel.ui_control(r"^ui\.K2C_Cheats_Button$", 2)
            screenshot("console-switched-off", step)
            raw = phone.request("cheat_console", action="dump").get("dump") or []
            column["after"] = console_dump_rows(raw)
            column["layout_after"] = console_dump_column(raw)
            zoom = phone.request("mod_zoom")
            if column.get("on") and column.get("before"):
                back = console_button_problems(column["on"], zoom["screen_width"], zoom["screen_height"],
                                               before=column["before"], after=column["after"])
            else:
                back = ["no dumps of the page before and with the button"]
            found["column_after"] = {"layout": column["layout_after"], "problems": back}
            step.evidence.append({"row": after, "allowed": state["allowed"], "console_button": state["console_button"],
                                  "marked": state["marked"], "mark_label": state["mark_label"], "column_problems": back})
            step.ok = (after.get("value") == "OFF" and not state["allowed"] and not state["console_button"]
                       and control is None and state["marked"] and state["mark_label"] and not back)
            step.detail = (f"row {after.get('value')}, allowed {state['allowed']}, button shown {state['console_button']} "
                           f"(reported {control is not None}), marked {state['marked']}, CHEATED {state['mark_label']}, "
                           f"column {column['layout_after'].get('shifted')} shifted, pivot {column['layout_after'].get('pivot_y')}"
                           + (f"; problems: {back}" if back else ""))

        ok = panel.run_step("setup_new_campaign_console_off", setup)
        ok = ok and panel.run_step("menu_open_by_corner_tap", panel.open_menu)
        if ok:
            main_depth["value"] = depth() or 0
        ok = ok and panel.run_step("main_page_before_the_switch", page_before)
        ok = ok and panel.run_step("mod_page_switch_on_by_tap", switch_on)
        ok = ok and panel.run_step("back_by_tap_to_the_main_page", back_to_main)
        if ok:
            panel.run_step("console_button_fits", button)
            if panel.run_step("console_opens_by_tap", open_sheet):
                panel.run_step("coins_by_keyboard_done_key", run_by_done_key)
                panel.run_step("coins_by_run_button_tap", run_by_button)
                panel.run_step("close_by_tap_closes_the_sheet_only", close_by_tap)
                panel.run_step("back_key_closes_the_sheet_only", back_key)
            panel.run_step("switch_off_by_tap_removes_the_button", switch_off)
    finally:
        if phone is not None:
            try:
                phone.quit()
            except Exception:
                pass
        game.kill()
        game.disable()
    report = panel.report()
    report.update(extra)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def pick(buttons: list[tuple[str, tuple[int, int, int, int], str]], pattern: str):
    """First reported control whose name matches ``pattern`` (case-insensitive), else the first
    whose object name or label does."""
    regex = re.compile(pattern, re.I)
    return (next((b for b in buttons if regex.search(b[0])), None)
            or next((b for b in buttons if regex.search(b[2])), None))


def dismiss_system_hints(device: Device, touch: Touch, sleep: Callable[[float], None] = time.sleep,
                         wait: float = 8.0) -> bool:
    """Close Android's one-time "Viewing full screen" hint if it appears over the game."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if "ImmersiveModeConfirmation" in device.shell("dumpsys window windows | grep -i ImmersiveModeConfirmation"):
            device.shell("uiautomator dump /data/local/tmp/k2c-ui.xml", timeout=60)
            xml = device.shell("cat /data/local/tmp/k2c-ui.xml")
            match = re.search(r'text="Got it"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)
            if match:
                x1, y1, x2, y2 = (int(v) for v in match.groups())
                touch.tap_px((x1 + x2) // 2, (y1 + y2) // 2)
            else:
                touch.tap(0.708, 0.463)
            return True
        sleep(1.0)
    return False


def touch_smoke(device: Device, client=None, *, fresh: bool = True, out_dir: Path | None = None) -> dict:
    """Drive the installed port by touch alone, from launch to a running game, and report.

    With ``fresh`` (the default) the app's data is cleared first, so the run starts at the
    first-run biome select. ``client`` is an optional connected ``k2c.automation.Client``; its
    ``state()`` is added to each step's evidence. The result is JSON-serialisable:
    ``{"ok": bool, "steps": [{"name", "ok", "detail", "seconds", "evidence"}], ...}``, also written with
    the screenshots to ``out_dir`` (default ``work/reports/touch-smoke-<serial>/report.json``).
    """
    out_dir = Path(out_dir or Path(__file__).resolve().parents[1] / "work" / "reports" / f"touch-smoke-{device.serial}")
    smoke = Smoke(device, client, out_dir=out_dir)
    report = smoke.run(fresh=fresh)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    # Every line the game logged during the run: the steps keep only what they waited for, and
    # what happens between two steps (a second turn of the carousel, a popup) is in none of them.
    (out_dir / "game-log.txt").write_text("\n".join(smoke.log.lines) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python -m k2c.touch", description="touch-only smoke run on a device")
    parser.add_argument("--keep-data", action="store_true", help="do not clear the app's data first")
    args = parser.parse_args(argv)
    from . import devicelock
    device = Device.pick()
    with devicelock.one_run_at_a_time(device.serial, "a touch run (k2c.touch)"):
        report = touch_smoke(device, fresh=not args.keep_data)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
