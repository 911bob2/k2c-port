# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device run: the installed port on a phone or emulator, end to end, with a report.

    python -m k2c devicetest [--soak-minutes 30] [--parts play,soak,extras] [--out DIR]

What it does, in order, all through the automation channel (docs/port/automation.md) and adb. The run
has three parts that can each be made by itself (``--parts``; the test runner has a suite for
each, so one that failed is repeated without the others): ``play`` is steps 2 to 4, ``soak`` is
step 5 (by itself it starts a campaign of its own), ``extras`` is step 7; every part keeps and
restores the saves (step 1) and looks through the logs (step 6):

1. keeps the saves that are on the device (exported to the report folder, restored at the end);
2. starts from a clean install state, starts a new campaign;
3. passes five in-game nights in time lapse (the game's own day and night logic runs, the clock
   is advanced), checking day and night flips;
4. saves, kills the app the way a swiped-away app is killed, starts it again, continues, and
   compares day, island, purse and the monarch's position with what was saved;
5. soaks at normal speed for ``--soak-minutes`` (default 30; one in-game day is four minutes, so
   the default spans seven more nights) with scripted riding, sampling state, memory and the
   process id, and measuring frame times for a minute; the monarchs are made invulnerable for
   this part (a test hook of the game's own debug panel) so an unattended run keeps its crown;
6. looks through the device log for crashes and through the game's log for exceptions;
7. checks the optional extras by touch: the Mod page of the options menu, the coin and stamina
   numbers, the zoom (``touch.touch_mod_settings``; report and screenshots under ``extras/``), and
   the debug console (``touch.touch_debug_console``; under ``debug-console/``).

The report is written to ``work/reports/device-<serial>/`` as ``report.json`` and ``report.txt``.
"""
from __future__ import annotations

import argparse
import json
import secrets
import socket
import statistics
import sys
import time
from pathlib import Path

from . import saves
from .androidsdk import ToolError
from .automation import GATE_PROPERTY, AutomationError, Client, gate_value
from .device import PORT_ACTIVITY, PORT_PACKAGE, Device

REPORTS = Path(__file__).resolve().parents[1] / "work" / "reports"
DEVICE_PORT = 38400
NIGHTS = 5
#: The parts of the device run, in the order they are made. Each can be run by itself.
PARTS = ("play", "soak", "extras")
REAL_SECONDS_PER_GAME_DAY = 240
# During the soak a request without an answer is counted and the run goes on; this much silence
# in one stretch ends it.
MAX_SILENCE_SECONDS = 300
# How often the soak looks at the frames (each look is up to a minute of them).
FRAME_LOOK_EVERY_SECONDS = 300
CRASH_MARKERS = ("FATAL EXCEPTION", "Fatal signal", "*** *** ***", "ANR in", "Force finishing activity",
                 "has died", "Process crashed")
PROGRESS_FIELDS = ("day", "land", "biome", "coins")


class Step:
    """One line of the report: what was checked, whether it held, and the evidence."""

    def __init__(self, report: dict, say):
        self.report, self.say = report, say

    def check(self, name: str, ok: bool, detail: str = "", **evidence) -> bool:
        self.report["steps"].append({"name": name, "ok": bool(ok), "detail": detail, **evidence})
        self.say(f"  [{'ok' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))
        return bool(ok)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Game:
    """The port on a device with its automation channel forwarded to this machine."""

    def __init__(self, device: Device, package: str = PORT_PACKAGE, activity: str = PORT_ACTIVITY):
        self.device, self.package, self.activity = device, package, activity
        self.token = secrets.token_hex(8)
        self.host_port = _free_port()
        self.client: Client | None = None
        self.cold_start_ms: list[int] = []

    def enable(self) -> None:
        # The property holds the token's hash: any app on the device can read properties.
        self.device.shell(f"setprop {GATE_PROPERTY} {gate_value(DEVICE_PORT, self.token)}")
        self.device.adb("forward", f"tcp:{self.host_port}", f"tcp:{DEVICE_PORT}")

    def disable(self) -> None:
        self.close()
        self.device.shell(f"setprop {GATE_PROPERTY} ''")
        self.device.adb("forward", "--remove", f"tcp:{self.host_port}", check=False)

    def start(self, timeout: float = 180.0) -> Client:
        """Cold-start the app and connect. The previous connection, if any, is dropped."""
        self.close()
        self.cold_start_ms.append(self.device.launch(self.package, self.activity).get("TotalTime", 0))
        self.client = self._connect(timeout)
        return self.client

    def _connect(self, timeout: float) -> Client:
        """Connect through the forwarded port.

        adb accepts the connection on this side even while the game does not listen yet and then
        drops it, so a connection that closes before the game's greeting is tried again.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                return Client.connect("127.0.0.1", self.host_port, self.token,
                                      timeout=max(5.0, deadline - time.monotonic()),
                                      alive=lambda: self.device.pid(self.package) is not None)
            except (AutomationError, OSError):
                if time.monotonic() >= deadline or self.device.pid(self.package) is None:
                    raise
                # A dialog about another app (System UI on a loaded emulator) can sit over the
                # game and keep it from starting; it is answered with "Wait" and reported.
                self.device.wait_out_foreign_dialog(self.package)
                time.sleep(1.0)

    def attach(self, timeout: float = 60.0) -> Client:
        """Connect to the app that is already running (started with the channel enabled)."""
        self.close()
        self.client = self._connect(timeout)
        return self.client

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None

    def kill(self) -> None:
        """What happens to an app that is swiped away or killed by the system: no goodbye."""
        self.close()
        self.device.stop(self.package)


def _progress(state: dict) -> dict:
    return {key: state.get(key) for key in PROGRESS_FIELDS}


def _wait_for(client: Client, wanted, timeout: float, interval: float = 1.0) -> dict:
    deadline = time.monotonic() + timeout
    state = client.state()
    while not wanted(state) and time.monotonic() < deadline:
        time.sleep(interval)
        state = client.state()
    return state


def _crash_scan(device: Device, package: str, out_dir: Path, step: "Step", what: str = "") -> None:
    """One check: nothing in the device's crash buffer and no crash marker of the app in its log
    since the log was last cleared. The lines found are kept beside the report."""
    crash_lines = [line for line in device.adb("logcat", "-d", "-b", "crash", check=False).splitlines()
                   if line.strip() and not line.startswith("-----")]
    main_log = device.adb("logcat", "-d", "-t", "20000", check=False)
    marked = [line for line in main_log.splitlines() if package in line and any(m in line for m in CRASH_MARKERS)]
    name = "crash-log" + ("-" + "-".join(what.lower().split()) if what else "") + ".txt"
    (out_dir / name).write_text("\n".join(crash_lines + marked) + "\n", encoding="utf-8")
    step.check("no crash in the device log" + (f" ({what})" if what else ""), not crash_lines and not marked,
               f"{len(crash_lines)} crash-buffer lines, {len(marked)} crash markers")


def run(device: Device, out_dir: Path, *, soak_minutes: float = 30.0, package: str = PORT_PACKAGE,
        activity: str = PORT_ACTIVITY, say=print, parts: tuple[str, ...] = PARTS) -> dict:
    unknown = [part for part in parts if part not in PARTS]
    if unknown or not parts:
        raise ToolError(f"unknown part(s) of the device run: {unknown or 'none given'}; known: {', '.join(PARTS)}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    installed = device.installed(package)
    if installed is None:
        raise ToolError(f"{package} is not installed on {device.serial}; install the APK first "
                        "(python -m k2c device install <apk>)")
    report: dict = {"device": device.describe(), "package": package, "installed": installed,
                    "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "soak_minutes": soak_minutes,
                    "parts": [part for part in PARTS if part in parts], "steps": []}
    step = Step(report, say)
    game = Game(device, package, activity)
    game.enable()
    backup = out_dir / ("saves-before" + saves.EXTENSION)
    backup.unlink(missing_ok=True)
    had_saves = False
    try:
        # 1. keep what is on the device
        say("device: keeping the saves that are on the device")
        try:
            saves.export_from_device(device, backup, package)
            had_saves = True
        except saves.SaveError as error:
            if "no saves yet" not in str(error):
                raise
        report["saves_kept"] = had_saves

        client = None
        if "play" in parts:
            # 2. clean state; touch alone from the first screen to a running game
            say("device: touch only, from the first screen of a clean install to a running game")
            game.kill()
            device.clear_log()
            from .touch import touch_smoke
            touched = touch_smoke(device, fresh=True)
            report["touch"] = touched
            untouched = [item["name"] for item in touched["steps"] if not item["ok"]]
            step.check("touch alone: first-run screens, a new campaign, riding, paying, the pause menu, the back key",
                       touched["ok"], f"{len(touched['steps']) - len(untouched)}/{len(touched['steps'])} steps"
                       + (f"; failed: {', '.join(untouched[:5])}" if untouched else ""))
            client = None
            if device.pid(package) is not None:
                try:
                    client = game.attach()
                    if client.state()["game_state"] != "Playing":
                        game.close()
                        client = None
                except (AutomationError, OSError):
                    game.close()
                    client = None
            if client is None:
                # The later checks do not depend on touch: start the campaign through the channel.
                say("device: starting the campaign through the automation channel")
                game.kill()
                device.shell(f"pm clear {package}")
                client = game.start()
                started = client.new_game()
                step.check("a new campaign reaches the Playing state (started through the automation channel)",
                           started.get("game_state") == "Playing", f"biome {started.get('biome')}, day {started.get('day')}")
            report["campaign_started_by"] = "touch" if not game.cold_start_ms else "automation"
            boot = client.events[0] if client.events else {}
            report["boot"] = {key: boot.get(key) for key in ("platform", "game_version", "unity_version", "mod_version")}
            step.check("the game runs and its automation channel answers", boot.get("event") == "boot",
                       f"{boot.get('platform')}, Unity {boot.get('unity_version')}, mod {boot.get('mod_version')}, "
                       f"campaign started by {report['campaign_started_by']}")

            # 3. five nights in time lapse
            say(f"device: {NIGHTS} nights in time lapse")
            client.timescale(20)
            first_day = client.state()["day"]
            samples, nights_seen, day = [], set(), first_day
            deadline = time.monotonic() + 900
            while day < first_day + NIGHTS and time.monotonic() < deadline:
                skipped = client.skip_time(2)
                samples.append((skipped["day"], skipped["night"], round(skipped["clock"], 2)))
                if skipped["night"]:
                    nights_seen.add(skipped["day"] if skipped["clock"] > 12 else skipped["day"] - 1)
                day = skipped["day"]
            client.timescale(1)
            days = [sample[0] for sample in samples]
            step.check(f"{NIGHTS} nights pass", day >= first_day + NIGHTS and len(nights_seen) >= NIGHTS,
                       f"day {first_day} -> {day}, nights seen after days {sorted(nights_seen)}", samples=samples)
            step.check("the day counter only moves forward, one day at a time",
                       all(0 <= b - a <= 1 for a, b in zip(days, days[1:])))
            after_nights = client.state()
            step.check("still playing, no exceptions so far",
                       after_nights["game_state"] == "Playing" and after_nights["exceptions_logged"] == 0,
                       f"state {after_nights['game_state']}, exceptions {after_nights['exceptions_logged']}")

            # 4. save, kill, start, continue
            say("device: save, kill the app, start it again, continue")
            client.request("input", move=1.0, gallop=True, seconds=3)
            time.sleep(3.5)
            saved = client.save()
            before, monarch_before = client.state(), client.request("player")
            step.check("the game writes its save", bool(saved.get("written")), f"{saved.get('size')} bytes at {saved.get('path')}")
            game.kill()
            time.sleep(2)
            client = game.start()
            try:
                continued = client.request("continue_game", timeout=300)
            except AutomationError as error:
                continued = {"error": str(error)}
            after, monarch_after = client.state(), client.request("player")
            step.check("after a restart the campaign continues", continued.get("game_state") == "Playing",
                       continued.get("error", f"day {continued.get('day')}"))
            step.check("progress is what was saved", _progress(before) == _progress(after),
                       f"saved {_progress(before)}, loaded {_progress(after)}")
            step.check("the monarch stands where it stood",
                       monarch_after.get("player") and abs(monarch_after["x"] - monarch_before["x"]) < 0.1
                       and monarch_after["has_crown"] == monarch_before["has_crown"],
                       f"x {monarch_before.get('x')} -> {monarch_after.get('x')}")

        if "soak" in parts:
            if client is None:
                # The soak by itself: it plays a campaign of its own, started through the channel.
                say("device: starting a campaign for the soak through the automation channel")
                game.kill()
                device.shell(f"pm clear {package}")
                device.clear_log()
                client = game.start()
                started = client.new_game()
                step.check("a new campaign reaches the Playing state (started through the automation channel)",
                           started.get("game_state") == "Playing", f"biome {started.get('biome')}, day {started.get('day')}")
            # 5. soak at normal speed, with a record of what the PC was busy with meanwhile: an
            #    emulator that does not get its share of the PC stalls, whatever the game does.
            from . import hostload
            load_log, soak_started = out_dir / "hostload-soak.jsonl", time.strftime("%Y-%m-%dT%H:%M:%S")
            with hostload.Sampler(load_log, interval=5.0, serial=device.serial, adb=str(device.sdk.adb)):
                soak = _soak(device, game, client, soak_minutes, say)
            soak["host"] = hostload.summary(hostload.load(load_log, since=soak_started))
            for look in soak.get("frame_looks") or []:
                look["host"] = hostload.summary(hostload.load(load_log, since=look["from"], until=look["to"]))
                # Only an emulator shares the PC's processor, memory and graphics card.
                look["host_pressure"] = hostload.pressure(look["host"]) if report["device"].get("emulator") else []
            report["soak"] = soak
            step.check(f"{soak_minutes:g}-minute soak: the process never restarted",
                       soak["pids"] == [soak["pids"][0]] and soak["samples"] >= max(1, int(soak_minutes * 2)),
                       f"pid {soak['pids']}, {soak['samples']} samples over {soak['seconds']:.0f} s")
            step.check("soak: the game kept running and time kept passing",
                       soak["not_playing"] == 0 and soak["days_passed"] >= int(soak_minutes * 60 / REAL_SECONDS_PER_GAME_DAY) - 1,
                       f"day {soak['day_start']} -> {soak['day_end']} ({soak['days_passed']} nights at normal speed), "
                       f"{soak['not_playing']} samples outside Playing")
            step.check("soak: the game answered every request within 30 s", soak["unanswered"] == 0,
                       "all answered" if soak["unanswered"] == 0 else
                       f"{soak['unanswered']} unanswered, longest silence {soak['longest_silence_s']:.0f} s")
            step.check("soak: no exceptions in the game's log", soak["exceptions"] == 0, f"{soak['exceptions']} logged")
            step.check("soak: scripted riding moved the monarch", soak["distance_ridden"] > 20,
                       f"{soak['distance_ridden']:.0f} units")
            if soak.get("frame_looks"):
                paced, detail = pacing_verdict(soak["frame_looks"])
                step.check("soak: frame pacing", paced, detail)
            step.check("soak: memory stays bounded", soak["memory_growth_mb"] < 250,
                       f"{soak['memory_start_mb']:.0f} MB -> {soak['memory_end_mb']:.0f} MB (peak {soak['memory_peak_mb']:.0f})")

        if client is not None:
            # 6. the logs
            _crash_scan(device, package, out_dir, step)
            final = client.state()
            report["final_state"] = {key: final.get(key) for key in
                                     ("program_state", "game_state", "day", "land", "biome", "errors_logged", "exceptions_logged")}
            try:
                device.screenshot(out_dir / "final.png")
            except ToolError:
                pass
            client.quit()

        if "extras" in parts:
            # 7. the optional extras by touch (docs/port/mod-settings.md, docs/port/debug-console.md). Each
            #    routine clears the port's data; the saves that were on the device are put back below.
            say("device: the extras by touch (the Mod page, coin and stamina numbers, zoom)")
            from .touch import touch_debug_console, touch_mod_settings
            extras = touch_mod_settings(device, out_dir=out_dir / "extras", say=lambda *_: None)
            report["extras"] = extras
            missed = [item["name"] for item in extras["steps"] if not item["ok"]]
            step.check("extras by touch: the Mod page, coin and stamina numbers, zoom", extras["ok"],
                       f"{len(extras['steps']) - len(missed)}/{len(extras['steps'])} steps"
                       + (f"; failed: {', '.join(missed[:5])}" if missed else ""))
            _crash_scan(device, package, out_dir, step, "the Mod page by touch")
            say("device: the debug console by touch (its switch, the pause menu's button, a command, the mark)")
            console = touch_debug_console(device, out_dir=out_dir / "debug-console", say=lambda *_: None)
            report["debug_console"] = console
            missed = [item["name"] for item in console["steps"] if not item["ok"]]
            step.check("extras by touch: the debug console (switched on, a command run, the campaign marked, switched off)",
                       console["ok"], f"{len(console['steps']) - len(missed)}/{len(console['steps'])} steps"
                       + (f"; failed: {', '.join(missed[:5])}" if missed else ""))
            _crash_scan(device, package, out_dir, step, "the debug console by touch")
    except (AutomationError, ToolError, OSError) as error:
        # The report is still written, with the checks made so far and this as the last one.
        step.check("the run reached its end", False, f"{type(error).__name__}: {str(error).splitlines()[0]}")
    finally:
        game.kill()
        if had_saves:
            say("device: putting the saves back that were on the device")
            try:
                saves.import_to_device(device, backup, package)
                report["saves_restored"] = True
            except ToolError as error:
                report["saves_restored"] = False
                report["restore_error"] = str(error)
                say(f"device: restoring the saves failed: {error}; they are in {backup}")
        game.disable()
    report["cold_start_ms"] = game.cold_start_ms
    # Other apps' "isn't responding" dialogs that were answered with "Wait" (not a failure of the
    # port, but the reader should know the device showed them).
    report["system_dialogs"] = list(device.dialogs)
    report["passed"] = all(item["ok"] for item in report["steps"]) and report.get("saves_restored", True)
    report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.txt").write_text(summary(report) + "\n", encoding="utf-8")
    return report


def _soak(device: Device, game: Game, client: Client, minutes: float, say) -> dict:
    """Normal speed for ``minutes``: ride back and forth, sample state and memory every 20 s."""
    from . import bench
    say(f"device: soak for {minutes:g} minutes at normal speed")
    client.timescale(1)
    try:
        client.request("rulers_invulnerable", value=1)
        invulnerable = True
    except AutomationError:
        invulnerable = False
    start_state, start_player = client.state(), client.request("player")
    started = time.monotonic()
    deadline = started + minutes * 60
    pids, memory, not_playing, last_x, ridden, samples = [], [], 0, start_player.get("x", 0.0), 0.0, 0
    direction, next_ride, state = 1.0, started, start_state
    # Frames are looked at several times over the soak, not once: what an emulator shows in one
    # minute depends on what the PC was doing in that minute (see k2c/hostload.py).
    look_seconds, next_look, looks = min(60, minutes * 15), started + min(120, minutes * 30), []
    unanswered, silent_since, longest_silence = 0, None, 0.0

    def ask(command: str, **parameters) -> dict | None:
        """A request during the soak. One the game does not answer within 30 s is counted and the
        soak goes on, so that the report shows whether the game came back; five minutes of
        silence end the run. A closed connection (the game is gone) is not caught here."""
        nonlocal unanswered, silent_since, longest_silence
        try:
            reply = client.request(command, **parameters)
        except AutomationError as error:
            if "no reply" not in str(error):
                raise
            unanswered += 1
            silent_since = silent_since if silent_since is not None else time.monotonic() - 30.0
            longest_silence = max(longest_silence, time.monotonic() - silent_since)
            if longest_silence > MAX_SILENCE_SECONDS:
                raise AutomationError(f"the game has not answered for {longest_silence:.0f} s") from error
            return None
        if silent_since is not None:
            longest_silence, silent_since = max(longest_silence, time.monotonic() - silent_since), None
        return reply

    while time.monotonic() < deadline:
        now = time.monotonic()
        if now >= next_ride:
            # 12 s of riding each minute, alternating direction, every third time at a gallop.
            ask("input", move=direction, gallop=(int((now - started) // 60) % 3 == 0), seconds=12)
            direction, next_ride = -direction, now + 60
        if now >= next_look and (not looks or deadline - now >= look_seconds + 45):
            taken_from = time.strftime("%Y-%m-%dT%H:%M:%S")
            try:
                intervals, _, period = bench.capture_frames(device, game.package, look_seconds)
                frames = bench.frame_stats(intervals, device.refresh_rate() or (1000 / period if period else None))
                frames.update({"refresh_hz": device.refresh_rate(), "from": taken_from,
                               "to": time.strftime("%Y-%m-%dT%H:%M:%S")})
                looks.append(frames)
            except ToolError as error:
                say(f"device: frame times not measured: {error}")
            next_look = time.monotonic() + FRAME_LOOK_EVERY_SECONDS
        answer, player = ask("state"), ask("player")
        if answer is not None:
            state = answer
            samples += 1
            if state["game_state"] != "Playing":
                not_playing += 1
        if player is not None and player.get("player"):
            ridden += abs(player["x"] - last_x)
            last_x = player["x"]
        pid = device.pid(game.package)
        if pid not in pids:
            pids.append(pid)
        try:
            memory.append(device.memory_kb(game.package)["total_pss"] / 1024)
        except ToolError:
            pass
        time.sleep(max(0.0, min(20.0, deadline - time.monotonic())))
    end_state = ask("state") or state
    quarter = max(1, len(memory) // 4)
    return {
        "seconds": round(time.monotonic() - started, 1), "samples": samples, "pids": pids, "not_playing": not_playing,
        "unanswered": unanswered, "longest_silence_s": round(longest_silence, 1),
        "invulnerable_monarchs": invulnerable,
        "day_start": start_state["day"], "day_end": end_state["day"], "days_passed": end_state["day"] - start_state["day"],
        "exceptions": end_state["exceptions_logged"], "errors_logged": end_state["errors_logged"],
        "distance_ridden": round(ridden, 1), "frames": looks[0] if looks else None, "frame_looks": looks,
        "memory_start_mb": round(statistics.median(memory[:quarter]), 1) if memory else 0.0,
        "memory_end_mb": round(statistics.median(memory[-quarter:]), 1) if memory else 0.0,
        "memory_peak_mb": round(max(memory), 1) if memory else 0.0,
        "memory_growth_mb": round(statistics.median(memory[-quarter:]) - statistics.median(memory[:quarter]), 1) if memory else 0.0,
    }


def on_time(frames: dict) -> bool:
    """The typical frame is on time (the median within a tenth of the display's period), or the
    average rate is within a tenth of the refresh rate. The median is what the game does; the
    average and the 1% low also carry every stall of the device itself, and those are what the
    benchmark judges, against the official game under the same conditions."""
    refresh = frames.get("refresh_hz") or 60
    return bool(frames["median_frame_ms"] <= 1.1 * 1000.0 / refresh or frames["mean_fps"] >= 0.9 * refresh
                or frames.get("locked_to_refresh"))


def pacing_verdict(looks: list[dict]) -> tuple[bool, str]:
    """Whether the game paced its frames over the soak, from the looks taken at them.

    Every look taken while nothing else pressed on the device has to be on time. A look taken
    while the PC that runs an emulator was itself short of something (``host_pressure``, from
    k2c/hostload.py: its graphics card busy with another program, its memory used up) shows what
    the PC did in that minute; such looks are listed but do not count against the game. When
    every look was like that, one of them on time is still proof that the game can pace its
    frames; none on time fails, and the text says what the PC was short of. On a physical
    device no look is ever set aside.
    """
    def line(look: dict) -> str:
        text = f"{look.get('from', '')[11:16]} median {look['median_frame_ms']} ms, {look['mean_fps']} fps, 1% low {look['low_1pct_fps']} fps"
        return text.strip() + (" (PC busy)" if look.get("host_pressure") else "")

    clear = [look for look in looks if not look.get("host_pressure")]
    listing = "; ".join(line(look) for look in looks)
    if clear:
        late = [look for look in clear if not on_time(look)]
        return not late, f"{len(clear) - len(late)} of {len(clear)} looks on time" +             (f", {len(looks) - len(clear)} more set aside (PC busy)" if len(clear) < len(looks) else "") + ": " + listing
    kinds: dict[str, str] = {}               # one of each kind (they differ only in their numbers)
    for look in looks:
        for reason in look.get("host_pressure", []):
            kinds.setdefault(reason.split(" (")[0].split(":")[0], reason)
    reasons = list(kinds.values())
    if any(on_time(look) for look in looks):
        return True, f"on time in {sum(1 for look in looks if on_time(look))} of {len(looks)} looks, all taken while the PC was busy: " + listing
    return False, (f"not on time in any of {len(looks)} looks, and the PC was busy during every one of them, so this says "
                   f"nothing about the game: {listing}. What the PC was short of: " + "; ".join(reasons))


def summary(report: dict) -> str:
    device = report["device"]
    lines = [f"Device run: {device.get('model') or device.get('serial')} (Android {device.get('android')}, "
             f"{'emulator' if device.get('emulator') else 'physical device'}), package {report['package']} "
             f"{report['installed'].get('version_name')}",
             f"started {report['started']}, finished {report.get('finished', '?')}", ""]
    for item in report["steps"]:
        lines.append(f"[{'ok' if item['ok'] else 'FAIL'}] {item['name']}" + (f": {item['detail']}" if item["detail"] else ""))
    host = report.get("soak", {}).get("host")
    if host:
        from . import hostload
        lines.append("")
        lines.append("the PC during the soak: " + hostload.describe(host))
        for look in report["soak"].get("frame_looks") or []:
            for reason in look.get("host_pressure", []):
                lines.append(f"note: frames looked at from {look['from'][11:19]}: {reason}")
    if report.get("system_dialogs"):
        lines.append("")
        lines.append("note: the device showed \"isn't responding\" for " + ", ".join(sorted(set(report["system_dialogs"]))) +
                     f" ({len(report['system_dialogs'])} time(s)); answered with Wait")
    lines.append("")
    lines.append("RESULT: " + ("PASS" if report.get("passed") else "FAIL"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c devicetest", description=__doc__.splitlines()[0])
    parser.add_argument("--soak-minutes", type=float, default=30.0)
    parser.add_argument("--package", default=PORT_PACKAGE)
    parser.add_argument("--parts", default=",".join(PARTS),
                        help=f"comma-separated parts to run (default: all of {', '.join(PARTS)})")
    parser.add_argument("--out", type=Path, help="report folder (default: work/reports/device-<serial>)")
    args = parser.parse_args(argv)
    try:
        from . import devicelock
        device = Device.pick()
        with devicelock.one_run_at_a_time(device.serial, "a device run (k2c devicetest)"):
            report = run(device, args.out or REPORTS / f"device-{device.serial}", soak_minutes=args.soak_minutes,
                         package=args.package, parts=tuple(part.strip() for part in args.parts.split(",") if part.strip()))
    except (ToolError, AutomationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print()
    print(summary(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
