# SPDX-License-Identifier: AGPL-3.0-or-later
"""Measure an installed app from the outside, the same way for the port and for the official game.

Nothing is injected into the measured app and its files are not touched: everything comes from
Android's own services over adb. (For the comparison the port is first brought into a campaign
through its own automation channel and afterwards asked what it was showing; the official game
is only ever started, stopped and observed.)

* cold start: ``am start -W`` after a force-stop (time until the first activity frame);
* frame times: the present timestamps SurfaceFlinger keeps for the app's surface
  (``dumpsys SurfaceFlinger --latency``), sampled repeatedly and stitched together;
* memory: ``dumpsys meminfo`` (proportional set size), sampled during the run.

Two measurements are compared with the acceptance rule of the project: median frame time and
1% lows within 10%, memory within 20% and cold start within 25% of the reference, or the frame
rate locked at the display's refresh rate.

For the comparison the two games take turns in front of the device while their frames are
counted (``run_comparison``): whatever else the device, or the PC behind an emulator, is doing
at the time then lands on both.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import struct
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .androidsdk import ToolError
from .device import PORT_ACTIVITY, PORT_PACKAGE, Device

#: The official game from the Play Store. It is only ever started, stopped and observed from the
#: outside, exactly like the port; its files are never read.
OFFICIAL_PACKAGE = "com.rawfury.kingdom2crowns"
OFFICIAL_ACTIVITY = "com.unity3d.player.UnityPlayerActivity"
REPORTS = Path(__file__).resolve().parents[1] / "work" / "reports"

PENDING = 0x7FFFFFFFFFFFFFFF
LIMITS = {"median_frame_ms": 0.10, "low_1pct_fps": 0.10, "memory_mb": 0.20, "cold_start_ms": 0.25}


@dataclass
class Measurement:
    package: str
    device: dict
    seconds: float = 0.0
    frames: int = 0
    refresh_hz: float | None = None
    median_frame_ms: float | None = None
    mean_fps: float | None = None
    low_1pct_fps: float | None = None          # mean fps of the slowest 1% of frames
    p99_frame_ms: float | None = None
    locked_to_refresh: bool = False
    memory_mb: float | None = None             # median total PSS
    memory_peak_mb: float | None = None
    cold_start_ms: list[int] = field(default_factory=list)
    cold_start_median_ms: float | None = None
    surface: str | None = None
    capture_started: str | None = None         # wall-clock time the frame capture began
    stall_count: int = 0                       # frames of 100 ms or more
    stall_ms: float = 0.0                      # their total length
    stalls: list = field(default_factory=list)  # the first of them: [seconds into the capture, ms]
    host: dict = field(default_factory=dict)   # what the PC was busy with meanwhile (k2c/hostload.py)
    host_pressure: list = field(default_factory=list)


def frame_stats(intervals_ms: list[float], refresh_hz: float | None) -> dict:
    """Median, mean fps, 99th percentile and 1% low from frame intervals in milliseconds."""
    if len(intervals_ms) < 10:
        raise ToolError(f"only {len(intervals_ms)} frame intervals were captured; not enough to measure")
    ordered = sorted(intervals_ms)
    slowest = ordered[-max(1, len(ordered) // 100):]
    median = statistics.median(ordered)
    result = {"median_frame_ms": round(median, 3), "mean_fps": round(1000 * len(ordered) / sum(ordered), 2),
              "p99_frame_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))], 3),
              "low_1pct_fps": round(1000 / statistics.fmean(slowest), 2), "locked_to_refresh": False}
    if refresh_hz:
        period = 1000 / refresh_hz
        on_time = sum(1 for value in ordered if value <= period * 1.5) / len(ordered)
        # Locked: the typical frame takes one refresh period and fewer than 1% of frames are late.
        result["locked_to_refresh"] = abs(median - period) <= period * 0.03 and on_time > 0.99
    return result


def layer_names(listing: str) -> list[str]:
    """Layer names from ``dumpsys SurfaceFlinger --list``.

    Older Android versions print one name per line; newer ones wrap each name as
    ``RequestedLayerState{<name> parentId=... z=...}``.
    """
    names = []
    for line in listing.splitlines():
        line = line.strip()
        wrapped = re.match(r"RequestedLayerState\{(.*)\}$", line)
        if wrapped:
            line = re.sub(r"(?: (?:parentId|relativeParentId|z|mirrorId|layerStack)=\S+)+$", "", wrapped.group(1))
        if line:
            names.append(line)
    return names


def find_surface(device: Device, package: str) -> str:
    """The app's game surface as SurfaceFlinger names it (the buffer layer of a Unity player's SurfaceView)."""
    names = [name for name in layer_names(device.shell("dumpsys SurfaceFlinger --list"))
             if package + "/" in name and not name.startswith(("Background for", "Bounds for"))]
    for wanted in (lambda n: "SurfaceView[" in n and "(BLAST)" in n, lambda n: "SurfaceView[" in n,
                   lambda n: "(BLAST)" in n):
        for name in names:
            if wanted(name):
                return name
    raise ToolError(f"no surface of {package} found (is it in the foreground?)")


def _latency(device: Device, surface: str) -> tuple[float | None, list[int]]:
    lines = device.shell(f"dumpsys SurfaceFlinger --latency '{surface}'").split("\n")
    period = int(lines[0]) / 1e6 if lines and lines[0].strip().isdigit() else None
    stamps = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) == 3 and parts[1].isdigit():
            present = int(parts[1])
            if 0 < present < PENDING:
                stamps.append(present)
    return period, stamps


def capture_frames(device: Device, package: str, seconds: float, memory_samples: list[float] | None = None) -> tuple[list[float], str, float | None]:
    """Collect frame intervals (ms) of the app's surface for ``seconds``."""
    surface = find_surface(device, package)
    device.shell(f"dumpsys SurfaceFlinger --latency-clear '{surface}'")
    seen: set[int] = set()
    period = None
    deadline = time.monotonic() + seconds
    next_memory = time.monotonic()
    while time.monotonic() < deadline:
        period_now, stamps = _latency(device, surface)
        period = period_now or period
        seen.update(stamps)
        if memory_samples is not None and time.monotonic() >= next_memory:
            try:
                memory_samples.append(device.memory_kb(package)["total_pss"] / 1024)
            except ToolError:
                pass
            next_memory = time.monotonic() + 5
        time.sleep(0.7)       # the buffer holds 127 frames: about two seconds at 60 Hz
    ordered = sorted(seen)
    intervals = [(b - a) / 1e6 for a, b in zip(ordered, ordered[1:])]
    # A gap of more than a second is a pause in sampling or an app stall the buffer lost, not a frame.
    return [value for value in intervals if value < 1000], surface, period


def measure(device: Device, package: str, activity: str, seconds: float = 60, warmup: float = 20,
            cold_starts: int = 3, prepare=None, load_log: Path | None = None) -> Measurement:
    """Cold-start the app several times, then measure frames and memory for ``seconds``.

    ``prepare`` (optional) is called after the last start and the warm-up, to bring the app into
    the scene to measure (for example by sending input).
    """
    result = Measurement(package, device.describe())
    result.cold_start_ms = cold_starts_of(device, package, activity, cold_starts)
    result.cold_start_median_ms = statistics.median(result.cold_start_ms)
    time.sleep(warmup)
    device.wait_out_foreign_dialog(package)     # a system dialog over the app would be what gets measured
    if prepare:
        prepare(device)
    memory: list[float] = []
    started = time.monotonic()
    result.capture_started = time.strftime("%Y-%m-%dT%H:%M:%S")
    if load_log is not None:
        # What the PC is busy with while the frames are counted: an emulator that does not get
        # its share of the PC (memory paged out, cores taken) stalls, whatever the game does.
        from . import hostload
        with hostload.Sampler(load_log, serial=device.serial, adb=str(device.sdk.adb)):
            intervals, result.surface, period = capture_frames(device, package, seconds, memory)
        result.host = hostload.summary(hostload.load(load_log, since=result.capture_started))
        result.host_pressure = hostload.pressure(result.host)
    else:
        intervals, result.surface, period = capture_frames(device, package, seconds, memory)
    result.seconds = round(time.monotonic() - started, 1)
    return _fill(result, intervals, period, memory)


def _fill(result: Measurement, intervals: list[float], period: float | None, memory: list[float]) -> Measurement:
    """The numbers of a measurement from its frame intervals (ms) and memory samples (MB)."""
    elapsed, stalls = 0.0, []
    for value in intervals:
        if value >= 100:
            stalls.append([round(elapsed / 1000, 1), round(value)])
        elapsed += value
    result.stall_count, result.stall_ms, result.stalls = len(stalls), round(sum(s[1] for s in stalls)), stalls[:80]
    result.refresh_hz = result.device.get("refresh_hz") or (round(1000 / period, 2) if period else None)
    result.frames = len(intervals)
    for key, value in frame_stats(intervals, result.refresh_hz).items():
        setattr(result, key, value)
    if memory:
        result.memory_mb, result.memory_peak_mb = round(statistics.median(memory), 1), round(max(memory), 1)
    return result


def compare(port: Measurement, reference: Measurement) -> dict:
    """Apply the acceptance rule. Returns rows for a table and the verdict."""
    rows, failures = [], []
    for key, limit in LIMITS.items():
        ours, theirs = getattr(port, key if key != "cold_start_ms" else "cold_start_median_ms"), \
                       getattr(reference, key if key != "cold_start_ms" else "cold_start_median_ms")
        if ours is None or theirs is None or not theirs:
            rows.append({"metric": key, "port": ours, "reference": theirs, "difference": None, "limit": limit, "ok": False})
            failures.append(key)
            continue
        higher_is_better = key == "low_1pct_fps"
        difference = (theirs - ours) / theirs if higher_is_better else (ours - theirs) / theirs
        ok = difference <= limit
        if not ok and key in ("median_frame_ms", "low_1pct_fps") and port.locked_to_refresh:
            ok = True               # the alternative criterion: locked at the display's refresh rate
        rows.append({"metric": key, "port": ours, "reference": theirs, "difference": round(difference, 4),
                     "limit": limit, "ok": ok})
        if not ok:
            failures.append(key)
    return {"rows": rows, "port_locked_to_refresh": port.locked_to_refresh,
            "reference_locked_to_refresh": reference.locked_to_refresh, "passed": not failures, "failed": failures}


def table(comparison: dict) -> str:
    names = {"median_frame_ms": "median frame time (ms)", "low_1pct_fps": "1% low (fps)",
             "memory_mb": "memory, PSS (MB)", "cold_start_ms": "cold start (ms)"}
    lines = [f"{'metric':26s} {'port':>10s} {'official':>10s} {'difference':>11s} {'limit':>7s}  result",
             "-" * 76]
    for row in comparison["rows"]:
        difference = "n/a" if row["difference"] is None else f"{row['difference'] * 100:+.1f}%"
        lines.append(f"{names[row['metric']]:26s} {str(row['port']):>10s} {str(row['reference']):>10s} {difference:>11s} "
                     f"{row['limit'] * 100:>6.0f}%  {'ok' if row['ok'] else 'FAIL'}")
    lines.append(f"port locked to display refresh: {comparison['port_locked_to_refresh']}; "
                 f"official locked: {comparison['reference_locked_to_refresh']}")
    lines.append("RESULT: " + ("PASS" if comparison["passed"] else "FAIL (" + ", ".join(comparison["failed"]) + ")"))
    return "\n".join(lines)


def prepare_port_campaign(game, say=print) -> dict:
    """Bring the port to where an installation that has been played is: a campaign under way,
    its monarch chosen, saved. The next cold start then goes straight into the game, which is
    the scene to measure. Done through the port's own automation channel (``game`` is a
    ``devicetest.Game`` with the channel enabled); the app is stopped again afterwards.
    """
    from .automation import AutomationError
    client = game.start()
    steps = []
    try:
        state = client.request("continue_game", timeout=300)
        steps.append("continued the saved campaign")
    except AutomationError:
        client.new_game()
        steps.append("started a new campaign")
        client.save()
        game.kill()
        time.sleep(2)
        client = game.start()
        state = client.request("continue_game", timeout=300)      # confirms the monarch it proposes
        steps.append("chose the monarch")
    client.save()
    game.kill()
    time.sleep(2)
    say(f"bench: the port has a campaign under way ({', '.join(steps)}; day {state.get('day')})")
    return {"steps": steps, "day": state.get("day"), "game_state": state.get("game_state")}


def new_campaign_started(official_scene: dict) -> bool:
    """Whether the official game was brought into a new campaign from its start menus (so that
    the port should be measured in a new campaign as well)."""
    return bool(official_scene.get("taps")) and bool(official_scene.get("in_campaign"))


def set_port_saves_aside(device: Device, package: str, out_dir: Path, game, say=print) -> Path | None:
    """Export the port's saves from the device to ``out_dir`` and clear the port's data, so that
    it starts a campaign of its own. Returns the archive to put back with
    :func:`restore_port_saves` (None when there were no saves). The port's own settings (the
    Mod page) go back to their defaults with the data, which is the state to compare."""
    from . import saves
    backup = Path(out_dir) / ("port-saves-before" + saves.EXTENSION)
    backup.unlink(missing_ok=True)
    kept = True
    try:
        saves.export_from_device(device, backup, package)
    except saves.SaveError as error:
        if "no saves yet" not in str(error):
            raise
        kept = False
    game.kill()
    device.shell(f"pm clear {package}")
    say("bench: the port starts a new campaign for the comparison"
        + (f"; its saves are kept in {backup} and put back afterwards" if kept else ""))
    return backup if kept else None


def restore_port_saves(device: Device, package: str, backup: Path, say=print) -> bool:
    """Put the saves back that :func:`set_port_saves_aside` kept. False (and where they are) on failure."""
    from . import saves
    try:
        device.stop(package)
        saves.import_to_device(device, backup, package)
        return True
    except ToolError as error:
        say(f"bench: putting the port's saves back failed: {str(error).splitlines()[0]}; they are in {backup}")
        return False


#: Share of pure-black pixels above which the screen is one of the game's start menus (biome,
#: difficulty, monarch: drawings on black) and not a scene of a campaign.
MENU_BLACK = 0.40
#: Where the start menus have their "select" strip (left, top, right, bottom as shares of the
#: screen), and the share of black in it while its label shows. Measured on the official game:
#: 0.63 to 0.69 with the label, 1.0 while the game loads, 0.0 under a picture or a popup.
SELECT_STRIP = (0.40, 0.89, 0.60, 0.96)
STRIP_WITH_LABEL = (0.30, 0.95)


def black_share(raw: bytes, box: tuple[float, float, float, float] | None = None) -> float:
    """Share of pure-black pixels in a raw screen capture, sampled on a grid.

    ``adb exec-out screencap`` without ``-p`` gives width, height and format (and on newer
    systems a colour space) as 32-bit words, then the RGBA rows. ``box`` limits the look to a
    part of the screen (left, top, right, bottom as shares of its width and height).
    """
    if len(raw) < 16:
        raise ToolError("the device returned no screen capture")
    width, height = struct.unpack_from("<II", raw)
    header = len(raw) - width * height * 4
    if width <= 0 or height <= 0 or header not in (12, 16):
        raise ToolError(f"unexpected screen capture: {len(raw)} bytes for {width}x{height}")
    left, top, right, bottom = box or (0.0, 0.0, 1.0, 1.0)
    x0, y0 = min(width - 1, round(width * left)), min(height - 1, round(height * top))
    x1, y1 = max(x0 + 1, round(width * right)), max(y0 + 1, round(height * bottom))
    step = max(1, min(x1 - x0, y1 - y0) // 64)
    black = total = 0
    for y in range(y0, y1, step):
        row = header + y * width * 4
        for x in range(x0, x1, step):
            at = row + x * 4
            total += 1
            black += raw[at] + raw[at + 1] + raw[at + 2] <= 6
    return black / total


def into_campaign_by_touch(device: Device, package: str, say=print, looks: int = 40, pause: float = 10.0) -> dict:
    """Bring a game that shows its start menus into a campaign, from outside, by touch.

    A game with a campaign under way starts straight into it; the screen is then a scene and
    nothing is tapped, ever. On a fresh installation the game shows its start menus (biome,
    difficulty, monarch), black screens with a "select" strip along the bottom; that strip is
    tapped until a scene shows, which starts a new campaign with the choices the game proposes.
    The strip is tapped only while its label shows on black: a black screen without it is the
    game loading (waited for, up to ``looks`` looks at the screen), and anything else there (a
    picture, a popup with buttons of its own) is never tapped. Only touch events through adb
    are used, the same for any app; the app itself is not touched.
    """
    from .touch import screen_size
    width, height = screen_size(device)
    x, y = round(width * 0.5), round(height * 0.926)
    done = looked = 0
    while True:
        # What is looked at and tapped must be the game: a system dialog over it is answered
        # first (see Device.wait_out_foreign_dialog), anything else in front is an error.
        device.wait_out_foreign_dialog(package)
        focus = device.shell("dumpsys window | grep mCurrentFocus")
        if package not in focus:
            raise ToolError(f"{package} is not in front ({focus.strip() or 'no focused window'})")
        raw = device.adb("exec-out", "screencap", binary=True, timeout=60)
        share = black_share(raw)
        if share < MENU_BLACK or looked == looks:
            break
        looked += 1
        if STRIP_WITH_LABEL[0] <= black_share(raw, SELECT_STRIP) <= STRIP_WITH_LABEL[1]:
            device.shell(f"input tap {x} {y}")
            done += 1
            time.sleep(pause)
        else:
            time.sleep(pause / 2)
    in_campaign = share < MENU_BLACK
    if done and in_campaign:
        time.sleep(20)          # the opening of the new campaign settles
    say(f"bench: {'a campaign is showing' if in_campaign else 'still on a menu'} after {done} tap(s) on the "
        f"select strip and {looked} look(s) at a black screen (black share {share:.2f})")
    return {"taps": done, "looks": looked, "black_share": round(share, 3), "in_campaign": in_campaign}


#: Seconds an app is given after it comes back to the front before its frames are counted.
SETTLE_SECONDS = 8


def cold_starts_of(device: Device, package: str, activity: str, count: int) -> list[int]:
    """Stop and start the app ``count`` times: the system's time to its first frame, each time.
    The app is left running after the last start."""
    times = []
    for _ in range(max(1, count)):
        device.stop(package)
        time.sleep(2)
        times.append(device.launch(package, activity)["TotalTime"])
        time.sleep(4)
    return times


def bring_to_front(device: Device, package: str, activity: str, timeout: float = 90.0) -> None:
    """Put an app in front. One that runs behind another resumes where it was; one the device
    has closed meanwhile starts anew (the caller sees that by its process id). A loaded device
    can take many seconds for this, and a dialog about another app ("isn't responding", System
    UI on a busy emulator) can sit in front instead: that one is answered with Wait."""
    device.shell(f"am start -n {package}/{activity}")
    deadline = time.monotonic() + timeout
    asked_again = False
    while True:
        focus = device.shell("dumpsys window | grep mCurrentFocus")
        if package in focus:
            return
        if time.monotonic() >= deadline:
            raise ToolError(f"{package} did not come to the front within {timeout:.0f} s "
                            f"(in front: {focus.strip() or 'nothing'})")
        device.wait_out_foreign_dialog(package)
        if not asked_again and time.monotonic() >= deadline - timeout / 2:
            device.shell(f"am start -n {package}/{activity}")      # the first request may have been lost
            asked_again = True
        time.sleep(0.5)


def back_into_play(device: Device, game, timeout: float = 20.0) -> dict:
    """Put the port back into its running campaign after it was behind another app.

    A mobile game saves and pauses when the player leaves it, and the port comes back showing its
    pause menu (port/mod/K2C.Mod/Android/AppLifecycle.cs); the official game was seen to resume
    straight into its scene. Measured as they come back, one would be a menu and the other a
    kingdom. The port is asked what it shows (its automation channel, ``game``), and if that is
    the menu, the back key closes it, from outside like any other input. Returns what it showed
    in the end, and whether the menu had to be closed.
    """
    client = game.attach(timeout=30)
    try:
        state = client.state()
        closed = state.get("game_state") == "Menu"
        if closed:
            device.shell("input keyevent KEYCODE_BACK")
            deadline = time.monotonic() + timeout
            while True:
                time.sleep(1.0)
                state = client.state()
                if state.get("game_state") != "Menu" or time.monotonic() >= deadline:
                    break
        return {"game_state": state.get("game_state"), "day": state.get("day"), "night": state.get("night"),
                "menu_closed": closed}
    finally:
        game.close()


def wait_until_it_draws(device: Device, package: str, timeout: float = 45.0, wanted: int = 15) -> bool:
    """Wait until the app in front shows frames again (``wanted`` of them within about two
    seconds). A game that comes back from behind another one needs a moment, on a loaded device
    many seconds; frames are counted from when it runs, not from when it was asked to."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            surface = find_surface(device, package)
            device.shell(f"dumpsys SurfaceFlinger --latency-clear '{surface}'")
            time.sleep(2.0)
            if len(_latency(device, surface)[1]) >= wanted:
                return True
        except ToolError:
            time.sleep(1.0)             # no surface yet
        if time.monotonic() >= deadline:
            return False


#: With an emulator, up to this many times the rounds asked for are measured, until enough of
#: them fell into a time when nothing pressed on the PC.
EXTRA_ROUNDS = 3


def pc_pressed(load_log: Path, windows: list[tuple[str, str]]) -> list[str]:
    """What pressed on the PC behind an emulator during these stretches of time, in words
    (k2c/hostload.py); empty when nothing did or nothing was recorded."""
    from . import hostload
    records = [record for since, until in windows for record in hostload.load(load_log, since=since, until=until)]
    return hostload.pressure(hostload.summary(records))


def code_note(port_abi: str | None, official_abi: str | None, device_abis: list[str]) -> str | None:
    """What to say when the two games do not run the same kind of machine code, else None.

    An x86_64 emulator image runs arm64 apps by translating their code as it runs. The official
    game ships arm64 code only, so beside an x86_64 build of the port it is the one that pays
    for the translation, and the comparison flatters the port. ``device_abis`` is the device's
    list with its own kind first."""
    if not port_abi or not official_abi or port_abi == official_abi:
        return None
    native = device_abis[0] if device_abis else None
    translated = [f"the {name} ({abi})" for name, abi in (("port", port_abi), ("official game", official_abi))
                  if native and abi != native]
    text = f"the two games ran different machine code: the port {port_abi}, the official game {official_abi}"
    if translated:
        text += (f"; this device runs {native} code itself and translates {' and '.join(translated)} as it runs, "
                 "which costs speed")
    return text + (". This is not a like-for-like comparison: repeat it with the port's build for "
                   f"{official_abi}.")


def turns(rounds: int) -> list[tuple[str, str]]:
    """The order of measurement: the official game and the port in turns, and who goes first
    changes from round to round, so that neither is always the later one of a pair."""
    return [("official", "port") if number % 2 == 0 else ("port", "official") for number in range(max(1, rounds))]


def run_comparison(device: Device, out_dir: Path, *, seconds: float = 60, warmup: float = 45, cold_starts: int = 3,
                   rounds: int = 6, port_package: str = PORT_PACKAGE, port_activity: str = PORT_ACTIVITY,
                   prepare_port: bool = True, official_by_hand: bool = False, say=print) -> dict:
    """Measure the port and the official game on one device, in turns, and compare them.

    Cold starts first, each game by itself: force-stopped and started ``cold_starts`` times. The
    official game goes first and is taken as it is on the device; left alone for ``warmup``
    seconds, a game with a campaign under way is in it, and if it shows its start menus instead
    (a fresh installation) it is brought into a new campaign by touch from outside
    (:func:`into_campaign_by_touch`). The port is then put into the same kind of scene
    (``prepare_port``): when the official game started a new campaign, the port's saves are set
    aside and it starts a new one as well (they are put back afterwards); otherwise it continues
    the campaign it has, or starts one if it has none.

    Frames and memory are then measured in turns (:func:`turns`), ``seconds`` in all for each
    game, split over ``rounds``: the game is put in front, resumes, and its frames are counted;
    then the other one. Both stay in memory the whole time. What the device and, with an
    emulator, the PC behind it are doing changes from minute to minute (another program taking
    the graphics card, memory running short, a phone warming up); measured one after the other,
    that lands on one game and not the other. Measured in turns it lands on both. The PC's state
    during each game's turns is in the report (k2c/hostload.py). With an emulator, a round during
    which something pressed on the PC (another program on its graphics card, its memory used up)
    is set aside and another one measured instead, up to ``EXTRA_ROUNDS`` times the rounds asked
    for; when the PC was busy almost throughout, all rounds count and the report says so. A
    physical device gets exactly ``rounds``.

    The port is put back into play before each of its turns (:func:`back_into_play`), and frames
    are counted from when the game in front draws again (:func:`wait_until_it_draws`).

    Afterwards the port is asked what it was showing; this goes through its automation channel,
    which idles during the measurement. With ``official_by_hand`` the tool waits instead until
    the person at the device has brought the official game into the campaign they want and
    pressed Enter here. A screenshot of what each one showed at the end is saved beside the
    report: the table counts when both show a running campaign.
    """
    from . import hostload
    from .automation import AutomationError
    from .devicetest import Game
    installs = {"port": device.installed(port_package), "official": device.installed(OFFICIAL_PACKAGE)}
    missing = [package for name, package in (("port", port_package), ("official", OFFICIAL_PACKAGE)) if installs[name] is None]
    if missing:
        raise ToolError(f"not installed on {device.serial}: {', '.join(missing)}. The comparison needs the port and "
                        "the official game from the Play Store on the same device.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    apps = {"official": (OFFICIAL_PACKAGE, OFFICIAL_ACTIVITY), "port": (port_package, port_activity)}
    measured = {name: Measurement(package, device.describe()) for name, (package, _) in apps.items()}
    scenes: dict[str, dict] = {"official": {"taken": "brought into its campaign by hand" if official_by_hand
                                            else "as it starts by itself", "screenshot": "official.png"}}

    def by_hand(_device) -> None:
        input("bench: bring the official game into a running campaign on the device, then press Enter here ... ")
        time.sleep(10)          # let the scene settle after the last touch

    def by_touch(target: Device) -> None:
        try:
            result = into_campaign_by_touch(target, OFFICIAL_PACKAGE, say)
        except (ToolError, ValueError) as error:
            result = {"error": str(error).splitlines()[0]}
        scenes["official"].update(result)
        if result.get("taps"):
            scenes["official"]["taken"] = "a new campaign, started by touch from its start menus"
        if result.get("in_campaign") is False:
            scenes["official"]["taken"] = "still on a start menu (taps did not bring it into a campaign)"
    into_campaign = by_hand if official_by_hand else by_touch

    def into_play() -> dict:
        """The port out of its pause menu before its frames are counted; what it showed is kept."""
        try:
            shown = back_into_play(device, game)
        except (AutomationError, ToolError, OSError) as error:
            shown = {"error": str(error).splitlines()[0]}
        scenes["port"].setdefault("turns", []).append(shown)
        return shown

    for package, _ in apps.values():
        device.stop(package)
    game = Game(device, port_package, port_activity) if prepare_port else None
    kept_saves = None
    taken = {name: {"turns": [], "period": None, "restarts": 0} for name in apps}
    turn_rows: list[dict] = []
    emulator = bool(device.describe().get("emulator"))
    rounds_measured: list[int] = []
    calm_rounds: list[int] = []
    port_away: dict[int, str] = {}      # round -> what the port showed instead of its campaign
    load_log = out_dir / "hostload.jsonl"
    load_log.unlink(missing_ok=True)
    try:
        # 1. The official game: its cold starts, then into its campaign. What it shows decides
        #    which scene the port is measured in.
        say(f"bench: the official game ({OFFICIAL_PACKAGE}): {cold_starts} cold starts, {warmup:.0f} s warm-up")
        measured["official"].cold_start_ms = cold_starts_of(device, *apps["official"], cold_starts)
        time.sleep(warmup)
        device.wait_out_foreign_dialog(OFFICIAL_PACKAGE)   # a system dialog over the app would be what gets measured
        into_campaign(device)

        # 2. The port: the same kind of scene, then its cold starts. The official game stays in
        #    memory behind it from here on.
        if game is not None:
            game.enable()
            scenes["port"] = {}
            # When the official game had to be brought into a new campaign from its start menus,
            # the port starts a new one too: whatever campaign it has (a kingdom of many days is
            # a busier scene) is set aside and put back afterwards.
            if new_campaign_started(scenes["official"]):
                try:
                    kept_saves = set_port_saves_aside(device, port_package, out_dir, game, say)
                    scenes["port"]["scene"] = "a new campaign, as the official game's"
                except ToolError as error:
                    scenes["port"]["scene_error"] = str(error).splitlines()[0]
                    say(f"bench: the port keeps the campaign it has: {scenes['port']['scene_error']}")
            try:
                scenes["port"]["prepared"] = prepare_port_campaign(game, say)
            except (AutomationError, ToolError, OSError) as error:
                scenes["port"]["prepared"] = {"error": str(error).splitlines()[0]}
                say(f"bench: the port could not be brought into a campaign: {scenes['port']['prepared']['error']}")
        say(f"bench: the port ({port_package}): {cold_starts} cold starts, {warmup:.0f} s warm-up")
        measured["port"].cold_start_ms = cold_starts_of(device, *apps["port"], cold_starts)
        time.sleep(warmup)
        device.wait_out_foreign_dialog(port_package)

        # 3. Frames and memory, in turns. Behind an emulator is a PC: a round during which
        #    something pressed on it (another program on its graphics card, its memory used up)
        #    is measured and kept in the report, but another round is added for it, up to
        #    EXTRA_ROUNDS times as many.
        wanted = max(1, rounds)
        per_turn = seconds / wanted
        say(f"bench: frames in turns, {wanted} rounds of {per_turn:.0f} s for each game")
        pids = {name: device.pid(package) for name, (package, _) in apps.items()}
        with hostload.Sampler(load_log, serial=device.serial, adb=str(device.sdk.adb)):
            # (On a phone nothing presses from outside, so the rounds asked for are the rounds
            # measured, unless the port was not in its campaign for one: see below.)
            for number, order in enumerate(turns(wanted * EXTRA_ROUNDS)):
                if len(calm_rounds) >= wanted:
                    break
                for name in order:
                    package, activity = apps[name]
                    bring_to_front(device, package, activity)
                    time.sleep(SETTLE_SECONDS)
                    pid = device.pid(package)
                    if pid != pids[name]:
                        # The device closed it while it was behind the other one: it has started
                        # anew and needs the time, and the official game maybe the taps, again.
                        taken[name]["restarts"] += 1
                        pids[name] = pid
                        time.sleep(warmup)
                        if name == "official":
                            into_campaign(device)
                    device.wait_out_foreign_dialog(package)
                    row = {"round": number + 1, "app": name}
                    if name == "port" and game is not None:
                        row["showing"] = into_play()
                    row["drawing"] = wait_until_it_draws(device, package)
                    started = time.strftime("%Y-%m-%dT%H:%M:%S")
                    memory: list[float] = []
                    intervals, measured[name].surface, period = capture_frames(device, package, per_turn, memory)
                    ended = time.strftime("%Y-%m-%dT%H:%M:%S")
                    mine = taken[name]
                    mine["turns"].append({"round": number + 1, "intervals": intervals, "memory": memory,
                                          "window": (started, ended)})
                    mine["period"] = period or mine["period"]
                    row.update({"from": started, "to": ended, "frames": len(intervals)})
                    if len(intervals) >= 10:
                        stats = frame_stats(intervals, None)
                        row.update(median_frame_ms=stats["median_frame_ms"], mean_fps=stats["mean_fps"],
                                   low_1pct_fps=stats["low_1pct_fps"])
                    turn_rows.append(row)
                busy = pc_pressed(load_log, [(row["from"], row["to"]) for row in turn_rows[-2:]]) if emulator else []
                for row in turn_rows[-2:]:
                    row["pc_busy"] = busy
                # A turn in which the port did not show its running campaign (it did not answer,
                # or its menu stayed) compares a kingdom with something else: on any device the
                # round does not count and another one is measured for it.
                away = [str(row["showing"].get("game_state") or row["showing"].get("error") or "no answer")
                        for row in turn_rows[-2:] if "showing" in row and row["showing"].get("game_state") != "Playing"]
                rounds_measured.append(number + 1)
                if away:
                    port_away[number + 1] = away[0]
                elif not busy:
                    calm_rounds.append(number + 1)

        # 4. What each one showed.
        for name, (package, activity) in apps.items():
            bring_to_front(device, package, activity)
            time.sleep(3)
            if name == "port" and game is not None:
                into_play()
                time.sleep(2)
            try:
                device.screenshot(out_dir / f"{name}.png")
            except ToolError as error:
                say(f"bench: no screenshot of the {name}: {error}")
    finally:
        if game is not None:
            game.disable()
        for package, _ in apps.values():
            device.stop(package)
        if kept_saves is not None:
            scenes["port"]["saves_restored"] = restore_port_saves(device, port_package, kept_saves, say)

    # Which rounds count: those during which nothing pressed on the PC, when there are enough of
    # them (at least half of what was asked for, and two); otherwise all of them, and the report
    # says that the PC was busy.
    wanted = max(1, rounds)
    enough = len(calm_rounds) >= min(wanted, max(2, (wanted + 1) // 2))
    counted = calm_rounds if enough else [number for number in rounds_measured if number not in port_away]
    set_aside = [number for number in rounds_measured if number not in counted]
    if not counted:
        raise ToolError("the port was not in its running campaign in any of its turns ("
                        + ", ".join(sorted(set(port_away.values()))) + "), so there is nothing to compare")
    for name, result in measured.items():
        mine = taken[name]
        mine["windows"] = [turn["window"] for turn in mine["turns"] if turn["round"] in counted]
        result.cold_start_median_ms = statistics.median(result.cold_start_ms)
        result.seconds = round(seconds / wanted * len(counted), 1)
        result.capture_started = mine["windows"][0][0] if mine["windows"] else None
        records = [record for since, until in mine["windows"] for record in hostload.load(load_log, since=since, until=until)]
        result.host = hostload.summary(records)
        result.host_pressure = hostload.pressure(result.host) if emulator else []
        _fill(result, [value for turn in mine["turns"] if turn["round"] in counted for value in turn["intervals"]],
              mine["period"], [value for turn in mine["turns"] if turn["round"] in counted for value in turn["memory"]])
    comparison = compare(measured["port"], measured["official"])
    text = table(comparison)
    if "port" in scenes:
        seen = [row.get("showing", {}) for row in turn_rows if row["app"] == "port" and row["round"] in counted]
        states = sorted({str(shown.get("game_state", shown.get("error", "?"))) for shown in seen}) or ["?"]
        days = [shown["day"] for shown in seen if shown.get("day") is not None]
        closed = sum(1 for shown in seen if shown.get("menu_closed"))
        scenes["port"]["measured_in"] = {"game_state": ", ".join(states), "day": days[-1] if days else None}
        text += (f"\nport measured in: {', '.join(states)}"
                 + (f", day {days[-1]}" if days else "")
                 + (f" ({scenes['port']['scene']})" if scenes["port"].get("scene") else "")
                 + (f"; before {closed} of its {len(seen)} turns its pause menu was closed (it shows it after being "
                    "behind another app)" if closed else "")
                 + f"; official: {scenes['official']['taken']} (see official.png; the table counts when both show "
                   "a running campaign)")
    text += (f"\nframes and memory were measured in turns: {len(rounds_measured)} rounds of {seconds / wanted:.0f} s "
             "for each game, both in memory throughout")
    if set_aside:
        why = sorted({reason.split(":")[0].split(" (")[0] for row in turn_rows if row["round"] in set_aside
                      for reason in row.get("pc_busy", [])})
        away = sorted({port_away[number] for number in set_aside if number in port_away})
        reasons = ([f"the PC behind the emulator was busy during them ({'; '.join(why)})"] if why else []) \
            + ([f"in {sum(1 for number in set_aside if number in port_away)} the port was not in its running campaign "
                f"when its frames were to be counted ({', '.join(away)})"] if away else [])
        text += (f"; {len(counted)} of them count, {len(set_aside)} are set aside because {' and because '.join(reasons)}"
                 "; set-aside turns are in brackets below")
    elif len(calm_rounds) < len(rounds_measured):
        text += (f"; the PC behind the emulator was busy during {len(rounds_measured) - len(calm_rounds)} of them, "
                 "too many to set aside, so all of them count")
    for name in ("official", "port"):
        result, mine = measured[name], taken[name]
        each = ", ".join(str(row.get("mean_fps", "?")) if row["round"] in counted else f"[{row.get('mean_fps', '?')}]"
                         for row in turn_rows if row["app"] == name)
        text += (f"\n{name}: {each} fps in its turns; {result.stall_count} frames of 100 ms or more "
                 f"({result.stall_ms / 1000:.1f} s in all)"
                 + (f"; the device closed it {mine['restarts']} time(s) while it was behind" if mine["restarts"] else "")
                 + (f"; meanwhile {hostload.describe(result.host)}" if emulator else ""))
    pressed = pc_pressed(load_log, [window for name in apps for window in taken[name]["windows"]]) if emulator else []
    if pressed:
        text += ("\nNOTE: " + "; ".join(pressed) + ". Both games were measured in turns under it, so neither got the "
                 "worse minutes; the numbers themselves say more about the PC than about either game.")
    described = device.describe()
    code = {name: (installs[name] or {}).get("abi") for name in apps}
    unlike = code_note(code["port"], code["official"], described.get("abis") or [])
    if unlike:
        text += "\nNOTE: " + unlike
    report = {"device": described, "seconds": seconds, "warmup": warmup, "cold_starts": cold_starts,
              "code": code, "like_for_like": unlike is None,
              "rounds": len(rounds_measured), "rounds_counted": counted, "rounds_set_aside": set_aside,
              "turns": turn_rows,
              "restarts": {name: taken[name]["restarts"] for name in apps},
              "port": asdict(measured["port"]), "official": asdict(measured["official"]), "scenes": scenes,
              "comparison": comparison, "table": text}
    (out_dir / "bench.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "bench.txt").write_text(report["table"] + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[2:] if argv is None else argv)
    if argv and argv[0] == "compare":
        parser = argparse.ArgumentParser(prog="k2c bench compare",
                                         description="Measure the port and the official game on one device and compare.")
        parser.add_argument("--seconds", type=float, default=60, help="seconds of frames for each game, over all rounds")
        parser.add_argument("--rounds", type=int, default=6, help="how many turns each game gets")
        parser.add_argument("--warmup", type=float, default=45)
        parser.add_argument("--cold-starts", type=int, default=3)
        parser.add_argument("--out", type=Path, help="report folder (default: work/reports/bench-<serial>)")
        parser.add_argument("--by-hand", action="store_true",
                            help="wait for you to bring the official game into its campaign before it is measured")
        args = parser.parse_args(argv[1:])
        try:
            from . import devicelock
            device = Device.pick()
            with devicelock.one_run_at_a_time(device.serial, "a benchmark (k2c bench compare)"):
                report = run_comparison(device, args.out or REPORTS / f"bench-{device.serial}", seconds=args.seconds,
                                        warmup=args.warmup, cold_starts=args.cold_starts, rounds=args.rounds,
                                        official_by_hand=args.by_hand)
        except ToolError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(report["table"])
        return 0 if report["comparison"]["passed"] else 1
    parser = argparse.ArgumentParser(prog="k2c bench", description=__doc__.splitlines()[0],
                                     epilog="`k2c bench compare` measures the port and the official game and compares them.")
    parser.add_argument("package")
    parser.add_argument("activity")
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--warmup", type=float, default=20)
    parser.add_argument("--cold-starts", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        from . import devicelock
        device = Device.pick()
        with devicelock.one_run_at_a_time(device.serial, "a measurement (k2c bench)"):
            result = measure(device, args.package, args.activity, args.seconds, args.warmup, args.cold_starts)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    text = json.dumps(asdict(result), indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
