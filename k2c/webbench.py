# SPDX-License-Identifier: AGPL-3.0-or-later
"""Benchmark of the browser build, in a real browser, inside a running campaign.

    python -m k2c web bench                      # every device class, dist/web
    python -m k2c web bench --class mid --seconds 60

What is measured: how long the page takes to load and the engine to start, how long a new
campaign takes to appear, then frame times while the monarch rides back and forth (median, 1%
low), the memory the page holds, and how many bytes went over the wire.

**Device classes.** The targets are phones; the automated run is on this PC, so each class is a
stand-in built from what Chrome can emulate, and the report says so:

* the page gets a phone's screen (CSS size, pixel ratio, touch, Chrome for Android's user agent),
  so the build takes its mobile paths and draws the buffer it would draw on such a phone;
* the page's main thread, where Unity's web player runs its whole frame, is slowed with the
  DevTools CPU throttle. The factor is calibrated, not guessed: a fixed JavaScript benchmark is
  run unthrottled, and the factor is this machine's score divided by the class's score. The
  benchmark is the "benchmark index" Lighthouse and Chrome DevTools use for their device presets
  (half building strings, half copying arrays, each for half a second), for which DevTools
  publishes reference scores: 1,000 for a Pixel 5 and 264 for a Moto G Power (2022). The classes
  here sit a little above those two phones: 1,250 for the mid-range class (Snapdragon 778G or
  7 Gen 1, Dimensity 7050, Exynos 1380; Geekbench 6 single-core about 1,000) and 420 for the
  low-end class (Snapdragon 680, Helio G85, Unisoc T606; about 400).

What this cannot show: the GPU (Chrome has no GPU throttle, and a desktop GPU is not a phone's
tile renderer), heat, and memory pressure from other apps. For those only a run on a real
phone counts.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import webrun, webserve
from .androidsdk import ToolError
from .bench import frame_stats

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORTS = REPO_ROOT / "work" / "reports" / "web-bench"

#: The benchmark index, as a page expression. Two loops of half a second each: how many times a
#: 10,000-character string can be built by appending, and how many times a 100,000-element array
#: can be copied element by element; each count divided by ten and by its duration in seconds, and
#: the two averaged. This is the definition behind Lighthouse's ``benchmarkIndex`` (written out
#: here from that definition), so the reference scores published for it apply.
BENCHMARK_INDEX_JS = """(() => {
  function strings() {
    const start = Date.now();
    let rounds = 0;
    while (Date.now() - start < 500) {
      let text = '';
      for (let i = 0; i < 10000; i++) text += 'a';
      if (text.length === 1) throw new Error('unreachable');
      rounds++;
    }
    return rounds / 10 / ((Date.now() - start) / 1000);
  }
  function arrays() {
    const a = [], b = [];
    for (let i = 0; i < 100000; i++) a[i] = b[i] = i;
    const start = Date.now();
    let rounds = 0;
    while (rounds % 10 !== 0 || Date.now() - start < 500) {
      const from = rounds % 2 === 0 ? a : b, to = rounds % 2 === 0 ? b : a;
      for (let i = 0; i < from.length; i++) to[i] = from[i];
      rounds++;
    }
    return rounds / 10 / ((Date.now() - start) / 1000);
  }
  return (Math.round(strings()) + Math.round(arrays())) / 2;
})()"""


@dataclass(frozen=True)
class DeviceClass:
    name: str
    stands_for: str
    benchmark_index: int | None         # the class's score; None: no throttle
    window: tuple[int, int]             # CSS pixels, landscape
    pixel_ratio: float
    mobile: bool
    target_fps: int
    memory_budget_mib: int | None       # for the whole tab: engine memory, page memory and what the GPU holds


CLASSES = {
    "desktop": DeviceClass("desktop", "this PC as it is", None, (1920, 1080), 1.0, False, 60, None),
    "mid": DeviceClass("mid", "mid-range phone: Snapdragon 778G / 7 Gen 1, Dimensity 7050, Exynos 1380 class, "
                              "6 to 8 GB RAM, 2400 x 1080 screen", 1250, (915, 412), 2.625, True, 60, 1500),
    "low": DeviceClass("low", "low-end phone: Snapdragon 680, Helio G85, Unisoc T606 class, 3 to 4 GB RAM, "
                              "1600 x 720 screen", 420, (800, 360), 2.0, True, 30, 800),
}
#: A frame-time median within this share above the target still counts (clock and vsync jitter).
TOLERANCE = 1.03
#: The mean frame rate must reach this share of the target as well.
MEAN_SHARE = 0.95


def benchmark_index(page, runs: int = 3) -> float:
    """This browser's benchmark index right now (the median of a few runs)."""
    return statistics.median(page.evaluate(BENCHMARK_INDEX_JS, timeout=30) for _ in range(runs))


def settle_throttle(score, host_index: float, target_index: float, rounds: int = 5,
                    within: float = 0.04) -> tuple[float, float]:
    """The throttle under which the benchmark scores ``target_index``, and what it scored there.
    ``score(rate)`` runs the benchmark under a throttle. The first guess is the ratio of the two
    scores; Chrome's throttle is not exactly proportional (it overshoots, more so at high
    factors), so each guess is corrected by what was scored under it."""
    rate = max(1.0, host_index / target_index)
    measured = host_index
    for _ in range(rounds):
        rate = round(rate, 2)
        if rate <= 1.0:
            return 1.0, host_index
        measured = score(rate)
        if abs(measured / target_index - 1) <= within:
            break
        rate = max(1.0, rate * measured / target_index)
    return rate, measured


def calibrate(headless: bool = True, classes: tuple[str, ...] = ()) -> tuple[float, dict[str, tuple[float, float]]]:
    """The host's unthrottled benchmark index and, for each of ``classes`` that has a score of its
    own, the throttle under which this Chrome scores it (with the score reached): measured in a
    fresh Chrome on an empty page."""
    from . import cdp
    import secrets
    profile = webrun.PROFILES / f"calibrate-{secrets.token_hex(4)}"
    browser = cdp.Browser.launch(profile_dir=profile, headless=headless)
    try:
        page = browser.page()
        host_index = benchmark_index(page)

        def score(rate: float) -> float:
            page.set_cpu_throttling(rate)
            try:
                return benchmark_index(page)
            finally:
                page.set_cpu_throttling(1)

        rates = {name: settle_throttle(score, host_index, CLASSES[name].benchmark_index)
                 for name in classes if CLASSES[name].benchmark_index}
        return host_index, rates
    finally:
        browser.close()


def throttle_for(host_index: float, target: DeviceClass) -> float:
    if not target.benchmark_index:
        return 1.0
    return max(1.0, round(host_index / target.benchmark_index, 2))


def chrome_memory(root_pid: int) -> dict:
    """Private memory of the Chrome started as ``root_pid``, by kind of process (MiB). Windows and Linux."""
    try:
        if os.name == "nt":
            script = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine,"
                      "@{n='Private';e={(Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue).PrivateMemorySize64}} "
                      "| ConvertTo-Json -Compress")
            done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60)
            rows = json.loads(done.stdout or "[]")
            processes = [(row["ProcessId"], row["ParentProcessId"], row.get("CommandLine") or "", row.get("Private") or 0)
                         for row in (rows if isinstance(rows, list) else [rows])]
        else:
            done = subprocess.run(["ps", "-eo", "pid=,ppid=,rss=,args="], capture_output=True, text=True, timeout=30)
            processes = []
            for line in done.stdout.splitlines():
                pid, parent, rss, *arguments = line.split(None, 3)
                processes.append((int(pid), int(parent), arguments[0] if arguments else "", int(rss) * 1024))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    family, grew = {root_pid}, True
    while grew:
        grew = False
        for pid, parent, _, _ in processes:
            if parent in family and pid not in family:
                family.add(pid)
                grew = True
    kinds: dict[str, float] = {}
    for pid, _, command, private in processes:
        if pid not in family:
            continue
        kind = "browser"
        for name in ("renderer", "gpu-process", "utility"):
            if f"--type={name}" in command:
                kind = name
        kinds[kind] = kinds.get(kind, 0.0) + private / 2**20
    result = {f"{kind.replace('-process', '')}_mib": round(value, 1) for kind, value in kinds.items()}
    result["tab_mib"] = round(kinds.get("renderer", 0.0) + kinds.get("gpu-process", 0.0), 1)
    return result


def _ride(client, seconds: float) -> None:
    """Keep the monarch riding back and forth for ``seconds`` (the scene scrolls the whole time)."""
    leg = max(4.0, seconds / 6)
    end = time.monotonic() + seconds
    direction = 1
    while time.monotonic() < end:
        client.request("input", move=direction, gallop=True, pay=False, seconds=leg + 1)
        time.sleep(min(leg, max(0.0, end - time.monotonic())))
        direction = -direction


def _sample(instance, seconds: float, warmup: float) -> dict:
    """What every run takes from a started instance: load marks, a new campaign, frame times
    while the monarch rides, memory as the page sees it, bytes on the wire."""
    import threading
    instance.wait_state("running", timeout=900)
    loaded = instance.numbers()
    client = instance.client(timeout=600)
    begin = time.monotonic()
    client.new_game(timeout=900)
    campaign_seconds = time.monotonic() - begin
    client.rulers_invulnerable(True)
    _ride(client, warmup)
    work_seconds = min(15.0, seconds / 2)
    rider = threading.Thread(target=_ride, args=(client, seconds + work_seconds + 5), daemon=True)
    rider.start()
    intervals = instance.frames(seconds)
    work = sorted(instance.work(work_seconds))
    rider.join(timeout=seconds + work_seconds + 30)
    numbers = instance.numbers()
    transferred = instance.evaluate(
        "(() => { let wire = 0, body = 0; for (const e of performance.getEntriesByType('resource')"
        ".concat(performance.getEntriesByType('navigation'))) { wire += e.transferSize || 0; "
        "body += e.decodedBodySize || 0; } return {wire, body}; })()")
    return {"loaded": loaded, "campaign_seconds": campaign_seconds, "intervals": intervals, "work": work,
            "numbers": numbers,
            "transferred": transferred, "fatal": instance.fatal_lines(), "state": client.state()}


def work_stats(times: list[float]) -> dict:
    """Median and 99th percentile of the frame callbacks' run times (milliseconds)."""
    if not times:
        return {"count": 0, "median_ms": None, "p99_ms": None}
    ordered = sorted(times)
    return {"count": len(ordered), "median_ms": round(statistics.median(ordered), 2),
            "p99_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))], 2)}


def _result(sample: dict, seconds: float, target_fps: int, memory: dict, memory_budget_mib: int | None,
            started: float, extra: dict) -> dict:
    numbers, loaded = sample["numbers"], sample["loaded"]
    stats = frame_stats(sample["intervals"], 60.0)
    tab_mib = memory.get("tab_mib")
    result = {
        **extra,
        "gpu": numbers.get("gpu"), "canvas": numbers.get("canvas"), "pixel_ratio": numbers.get("pixel_ratio"),
        # Which data pack the page took ("plain" or "astc") and whether this WebGL samples ASTC.
        "textures": numbers.get("textures"), "astc": numbers.get("astc"),
        "load": {"marks_ms": loaded["marks"], "page_to_running_s": round(loaded["marks"].get("running", 0) / 1000, 2),
                 "new_campaign_s": round(sample["campaign_seconds"], 2),
                 "whole_run_s": round(time.monotonic() - started, 1)},
        "frames": {"count": len(sample["intervals"]), "seconds": seconds, **stats},
        # The processor time of a frame (the page's frame callback), which a display that caps the
        # frame rate does not hide: the headroom under the target, or the miss.
        "work": work_stats(sample.get("work") or []),
        "memory": {"wasm_heap_mib": round((numbers.get("heap_bytes") or 0) / 2**20, 1),
                   "js_heap_mib": round((numbers.get("js_heap_bytes") or 0) / 2**20, 1), **memory},
        "download": {"wire_mib": round(sample["transferred"]["wire"] / 2**20, 2),
                     "unpacked_mib": round(sample["transferred"]["body"] / 2**20, 2)},
        "pack": numbers.get("pack"), "audio": numbers.get("audio"),
        "game": {key: sample["state"].get(key) for key in ("day", "game_state", "program_state")},
        "fatal_console_lines": sample["fatal"][:20],
    }
    result["verdict"] = {
        # The rate is held when the usual frame is on time and few are late: a median alone would
        # pass a game that drops every fourth frame on a display that caps the rest.
        "frame_time_ok": (stats["median_frame_ms"] <= 1000 / target_fps * TOLERANCE
                          and stats["mean_fps"] >= target_fps * MEAN_SHARE),
        "memory_ok": None if not memory_budget_mib or tab_mib is None else tab_mib <= memory_budget_mib,
        "no_fatal_lines": not sample["fatal"],
        "software_rendering": "swiftshader" in (numbers.get("gpu") or "").lower(),
    }
    return result


def measure(site: str, device: DeviceClass, *, host_index: float | None, seconds: float = 60, warmup: float = 20,
            headless: bool = True, say=print, rate: float | None = None, calibrated_index: float | None = None) -> dict:
    """One class's numbers. ``site`` is the URL the build is served at; ``rate`` is the CPU
    throttle to use (default: the plain ratio of the host's score and the class's)."""
    if rate is None:
        rate = throttle_for(host_index, device) if host_index else 1.0
    say(f"web bench: {device.name}: {device.window[0]} x {device.window[1]} at {device.pixel_ratio}, "
        f"CPU slowed {rate} times")
    started = time.monotonic()
    instance = webrun.launch(site, f"bench-{device.name}", window=device.window, mobile=device.mobile,
                             device_scale_factor=device.pixel_ratio, cpu_throttle=rate, headless=headless)
    try:
        sample = _sample(instance, seconds, warmup)
        memory = chrome_memory(instance.browser.process.pid) if getattr(instance.browser, "process", None) else {}
        index_under_throttle = benchmark_index(instance.page, runs=1) if rate > 1 else None
    finally:
        instance.kill()
    return _result(sample, seconds, device.target_fps, memory, device.memory_budget_mib, started,
                   {"class": asdict(device), "host_benchmark_index": host_index, "cpu_throttle": rate,
                    "benchmark_index_calibrated": calibrated_index,
                    "benchmark_index_under_throttle": index_under_throttle})


# -- Chrome on an Android device or emulator ----------------------------------------------------
CHROME_PACKAGE = "com.android.chrome"


def parse_meminfo(text: str) -> dict:
    """``dumpsys meminfo --package <chrome>``: total PSS per process (MiB) and the tab's share
    (the sandboxed renderer processes and the privileged GPU process)."""
    processes: dict[str, float] = {}
    name = None
    for line in text.splitlines():
        header = re.match(r"\*\* MEMINFO in pid \d+ \[([^\]]+)\]", line)
        if header:
            name = header.group(1)
            continue
        total = re.match(r"\s*TOTAL(?: PSS:)?\s+(\d+)", line)
        if total and name and name not in processes:
            processes[name] = round(int(total.group(1)) / 1024, 1)
    if not processes:
        return {}
    tab = sum(value for process, value in processes.items()
              if "sandboxed_process" in process or "privileged_process" in process)
    return {"processes_mib": processes, "tab_mib": round(tab, 1), "all_mib": round(sum(processes.values()), 1)}


def classify(index: float) -> str:
    """Which class a device with this benchmark index falls in (docs/port/web-port.md, W7): at or above
    the mid-range score "mid", else "low"."""
    return "mid" if index >= CLASSES["mid"].benchmark_index else "low"


def device_facts(adb: Path, serial: str | None) -> dict:
    def prop(name: str) -> str:
        done = subprocess.run([str(adb), *(["-s", serial] if serial else []), "shell", "getprop", name],
                              capture_output=True, text=True, timeout=30)
        return done.stdout.strip()
    facts = {key: prop(name) for key, name in (("model", "ro.product.model"), ("soc", "ro.soc.model"),
                                               ("hardware", "ro.hardware"), ("android", "ro.build.version.release"),
                                               ("abi", "ro.product.cpu.abi"))}
    facts["emulator"] = prop("ro.kernel.qemu") == "1" or prop("ro.boot.qemu") == "1"
    return facts


def measure_android(site_port: int, adb: Path, serial: str | None, *, seconds: float = 60, warmup: float = 20,
                    target_fps: int | None = None, say=print) -> dict:
    """The numbers from Chrome on the connected device. The device's own benchmark index decides
    which class's targets apply (``target_fps`` overrides): nothing is throttled or emulated."""
    started = time.monotonic()
    problem = webrun.android_chrome_problem(adb, serial)
    if problem:
        raise ToolError(problem)
    facts = device_facts(adb, serial)
    say(f"web bench: Chrome {webrun.android_chrome_version(adb, serial) or '?'} on {facts['model'] or 'the device'} "
        f"(Android {facts['android']}{', emulator' if facts['emulator'] else ''})")
    if facts["emulator"]:
        say(f"web bench: {EMULATOR_NOTE}")
    clock = webrun.android_clock(adb, serial)
    instance = webrun.launch_android(site_port, "bench-android", adb, serial)
    try:
        instance.page.call("Inspector.enable")      # a crash of the tab arrives as Inspector.targetCrashed
        # Measured as played: full screen in landscape, reached through the page's menu by touch.
        instance.wait_state("running", timeout=900)
        landscape = webrun.landscape_by_touch(instance)
        say(f"web bench: full screen {landscape['after']['width']} x {landscape['after']['height']} CSS px"
            + (f" ({landscape['error']})" if landscape.get("error") else ""))
        _patient_new_game(instance.client(timeout=600))
        sample = _sample(instance, seconds, warmup)
        memory = parse_meminfo(webrun.android_meminfo(adb, serial))
        index = benchmark_index(instance.page, runs=3)
        chrome = instance.browser.version().get("Browser")
        crashed = [event.get("params") for event in instance.page.events("Inspector.targetCrashed")]
    finally:
        instance.kill()
    deaths = webrun.android_chrome_deaths(adb, serial, clock)
    name = classify(index)
    device = CLASSES[name]
    result = _result(sample, seconds, target_fps or device.target_fps, memory, device.memory_budget_mib, started,
                     {"class": {**asdict(device), "name": name, "measured_on": "emulator" if facts["emulator"] else "device"},
                      "device": facts, "chrome": chrome, "host_benchmark_index": round(index), "cpu_throttle": 1.0,
                      "benchmark_index_under_throttle": None, "chrome_processes_died": deaths[:20],
                      "tab_crashed": crashed, "landscape": landscape})
    if facts["emulator"]:
        result["note"] = EMULATOR_NOTE
        result["verdict"]["acceptance"] = False
    return result


def _patient_new_game(client, wait: float = 900.0) -> None:
    """Makes ``client.new_game`` wait out the game's own 180 s limit: on a slow device (the
    emulator on a busy PC) the level can still be building when the game gives up on the command,
    and the page can be too busy building it to answer for half a minute; the campaign starts
    anyway, so the state is watched until it is ``Playing``."""
    from .automation import AutomationError
    plain = client.new_game

    def new_game(timeout: float = 200.0) -> dict:
        try:
            return plain(timeout=timeout)
        except AutomationError as error:
            if "did not start within" not in str(error) and "no reply" not in str(error):
                raise
        deadline = time.monotonic() + wait
        state: dict = {}
        while state.get("game_state") != "Playing" and time.monotonic() < deadline:
            try:
                state = client.request("state", timeout=60)
            except AutomationError as error:        # the page busy building the level for a while
                if "no reply" not in str(error):
                    raise
                continue
            if state.get("game_state") != "Playing":
                time.sleep(2)
        if state.get("game_state") != "Playing":
            raise AutomationError(f"new_game: the campaign did not start within {wait:.0f} s more ({state})")
        return state

    client.new_game = new_game


#: What an emulator's numbers are worth, printed and stored with them.
EMULATOR_NOTE = ("this is an emulator, a stand-in for a phone: its CPU is this PC's and its GPU is this PC's behind "
                 "the emulator's translation layer, so these numbers are no acceptance result; only a run on a real "
                 "phone counts")


def table(results: dict[str, dict]) -> str:
    rows = [("class", "throttle", "median ms", "1% low fps", "work ms", "target fps", "load s", "campaign s", "tab MiB",
             "wire MiB", "ok")]
    for name, result in results.items():
        verdict = result["verdict"]
        passed = verdict["frame_time_ok"] and verdict["memory_ok"] is not False and verdict["no_fatal_lines"]
        rows.append((name, f"{result['cpu_throttle']}x", f"{result['frames']['median_frame_ms']:.2f}",
                     f"{result['frames']['low_1pct_fps']:.1f}", str((result.get("work") or {}).get("median_ms", "?")),
                     str(result["class"]["target_fps"]),
                     f"{result['load']['page_to_running_s']:.1f}", f"{result['load']['new_campaign_s']:.1f}",
                     str(result["memory"].get("tab_mib", "?")), f"{result['download']['wire_mib']:.1f}",
                     "yes" if passed else "NO"))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths)) for row in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c web bench", description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default="dist/web", help="the built game (default: dist/web)")
    parser.add_argument("--class", dest="classes", action="append", choices=sorted(CLASSES),
                        help="device class to measure (repeatable; default: all)")
    parser.add_argument("--seconds", type=float, default=60, help="how long frames are sampled (default: 60)")
    parser.add_argument("--warmup", type=float, default=20, help="riding before the sampling starts (default: 20)")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    parser.add_argument("--android", nargs="?", const="", metavar="SERIAL",
                        help="measure in Chrome on the connected Android device or emulator instead (the one "
                             "adb sees, or the given serial; K2C_DEVICE also picks it). The device's own benchmark "
                             "index decides which class's targets apply")
    parser.add_argument("--target-fps", type=int, help="with --android: the frame rate to judge by")
    parser.add_argument("--out", default=str(REPORTS), help="where the report goes")
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not (root / "k2c-build.json").is_file():
        print(f"error: {root} holds no browser build (python -m k2c build --target web)", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = {}
    try:
        if args.android is not None:
            from .androidsdk import AndroidSdk
            serial = args.android or os.environ.get("K2C_DEVICE") or None
            from .automation import AutomationError
            with webserve.serve(root, port=0) as server:
                port = int(server.url.rstrip("/").rsplit(":", 1)[1])
                try:
                    results["android"] = measure_android(port, AndroidSdk.locate().adb, serial, seconds=args.seconds,
                                                         warmup=args.warmup, target_fps=args.target_fps)
                except AutomationError as error:
                    raise ToolError(f"the game on the device: {error}") from error
            (out / "android.json").write_text(json.dumps(results["android"], indent=2), encoding="utf-8")
            result = results["android"]
            print(f"web bench: benchmark index {result['host_benchmark_index']}: judged as the "
                  f"'{result['class']['name']}' class")
            print(table(results))
            if result.get("note"):
                print(f"note: {result['note']}")
            if result.get("chrome_processes_died"):
                print("Chrome processes that died during the run (device log):")
                for line in result["chrome_processes_died"]:
                    print(f"  {line}")
            if result.get("tab_crashed"):
                print(f"the tab crashed during the run: {result['tab_crashed']}")
            print(f"report: {out / 'android.json'}")
            verdict = result["verdict"]
            return 0 if verdict["frame_time_ok"] and verdict["memory_ok"] is not False and verdict["no_fatal_lines"] else 1
        names = args.classes or sorted(CLASSES)
        host_index, rates = calibrate(headless=not args.headed, classes=tuple(names))
        print(f"web bench: this machine's benchmark index: {host_index:.0f}")
        for name, (rate, reached) in rates.items():
            print(f"web bench: {name}: a CPU throttle of {rate} gives index {reached:.0f} "
                  f"(the class: {CLASSES[name].benchmark_index})")
        with webserve.serve(root, port=0) as server:
            for name in names:
                rate, reached = rates.get(name, (None, None))
                results[name] = measure(server.url, CLASSES[name], host_index=host_index, seconds=args.seconds,
                                        warmup=args.warmup, headless=not args.headed, rate=rate,
                                        calibrated_index=reached)
                (out / f"{name}.json").write_text(json.dumps(results[name], indent=2), encoding="utf-8")
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(table(results))
    print(f"report: {out}")
    passed = all(result["verdict"]["frame_time_ok"] and result["verdict"]["memory_ok"] is not False
                 and result["verdict"]["no_fatal_lines"] for result in results.values())
    return 0 if passed else 1
