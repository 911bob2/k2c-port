# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the PC and the emulator were busy with while a test ran.

    python -m k2c.hostload --out work/reports/hostload/run.jsonl [--serial emulator-5554]

A timing-sensitive test on an emulator (frame pacing, the benchmark, a 20-second wait) fails
when the emulator does not get its share of the PC. To tell that from a fault of the port, this
samples the host every few seconds and writes one JSON object per line:

``cpu``        percent of all cores busy (``cores`` threads on ``cores_physical`` cores);
               ``cores_busy`` how many of them are above 50 %,
               ``cores_parked`` how many the system has parked (Windows parks cores of its own
               accord, and on processors with two kinds of cores it does so when a game runs)
``memory``     MB available, percent used, MB of page file in use, hard page faults per second
``top``        the busiest processes: name, CPU in percent of one core, MB of memory
``emulator``   the emulator's own process(es): CPU in percent of one core, threads, MB, priority
``gpu``        per graphics adapter, the 3D load in percent and who causes it (Windows counters)
``guest``      with ``--serial``: the device's load average and its CPU counters

``summary()`` condenses a file for a report; ``Sampler`` runs the same thing in a thread around a
measurement. Process names stay on this machine (the file is under work/, which is not tracked).
Windows only for the parked cores and the GPU; the rest works wherever psutil does.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

EMULATOR_NAMES = ("qemu-system", "emulator")
COUNTERS = (r"\Processor Information(0,*)\Parking Status", r"\Memory\Pages/sec",
            r"\GPU Engine(*engtype_3D)\Utilization Percentage", r"\GPU Adapter Memory(*)\Dedicated Usage")


class Counters:
    """Windows performance counters through one long-running ``typeperf``, read line by line.
    The set of GPU users is fixed when it starts, so it is started again every so often."""

    def __init__(self, interval: float, restart_after: int = 20):
        self.interval, self.restart_after = max(1, round(interval)), restart_after
        self.latest: dict = {}
        self._proc = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        if sys.platform == "win32":
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(["typeperf", *COUNTERS, "-si", str(self.interval), "-sc", str(self.restart_after)],
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                              encoding="utf-8", errors="replace",
                                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError:
                return
            header = None
            for row in csv.reader(self._proc.stdout):
                if self._stop.is_set():
                    break
                if len(row) < 2:
                    continue
                if header is None:
                    header = [re.sub(r"^\\\\[^\\]+", "", name) for name in row]     # without the computer's name
                    continue
                if len(row) == len(header):
                    self.latest = self._read(header, row)
            self._proc.wait()
            if header is None:          # typeperf did not know the counters (another display language)
                time.sleep(30)

    @staticmethod
    def _read(header: list[str], row: list[str]) -> dict:
        parked, faults, engines, adapters = 0, None, {}, {}
        for name, text in zip(header[1:], row[1:]):
            try:
                value = float(text)
            except ValueError:
                continue
            if "Parking Status" in name and "_Total" not in name:
                parked += value >= 1
            elif name.endswith(r"\Pages/sec"):
                faults = round(value, 1)
            elif "GPU Engine" in name:
                found = re.search(r"pid_(\d+)_luid_(0x[0-9A-Fa-f]+_0x[0-9A-Fa-f]+)", name)
                if found and value > 0:
                    key = (int(found.group(1)), found.group(2))
                    engines[key] = engines.get(key, 0.0) + value
            elif "GPU Adapter Memory" in name:
                found = re.search(r"luid_(0x[0-9A-Fa-f]+_0x[0-9A-Fa-f]+)", name)
                if found:
                    adapters[found.group(1)] = round(value / 2**20)
        return {"parked": parked, "faults": faults, "engines": engines, "adapters": adapters}

    def stop(self) -> None:
        self._stop.set()
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()


def _guest(adb: str, serial: str) -> dict | None:
    try:
        out = subprocess.run([adb, "-s", serial, "shell", "cat /proc/loadavg; head -1 /proc/stat"],
                             capture_output=True, text=True, timeout=10).stdout.split("\n")
        load = out[0].split()
        ticks = [int(value) for value in out[1].split()[1:9]]      # user nice system idle iowait irq softirq steal
        return {"load1": float(load[0]), "runnable": load[3], "ticks": ticks}
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def sample_loop(out: Path, interval: float = 2.0, serial: str | None = None, adb: str | None = None,
                stop: threading.Event | None = None) -> None:
    import psutil
    out.parent.mkdir(parents=True, exist_ok=True)
    counters = Counters(interval)
    stop = stop or threading.Event()
    processes: dict[int, object] = {}
    page_faults: dict[int, tuple[int, float]] = {}                      # of the emulator: count so far, when read
    psutil.cpu_percent(percpu=True)
    physical = psutil.cpu_count(logical=False)
    last_guest, last_ticks, count = 0.0, None, 0
    try:
        with open(out, "a", encoding="utf-8") as handle:
            while not stop.wait(interval):
                count += 1
                cores = psutil.cpu_percent(percpu=True)
                memory, swap = psutil.virtual_memory(), psutil.swap_memory()
                busy, emulator, names = [], [], {}
                for process in psutil.process_iter(["pid", "name"]):
                    pid, name = process.info["pid"], process.info["name"] or "?"
                    names[pid] = name
                    known = processes.get(pid)
                    try:
                        if known is None:
                            processes[pid] = process
                            process.cpu_percent(None)                    # the first call only starts the clock
                            continue
                        cpu = known.cpu_percent(None)
                        if any(tag in name.lower() for tag in EMULATOR_NAMES):
                            held = known.memory_info()
                            entry = {"name": name, "pid": pid, "cpu": round(cpu, 1), "threads": known.num_threads(),
                                     "mb": round(held.rss / 2**20), "priority": str(known.nice())}
                            # Page faults of the emulator itself (every kind, also those answered from
                            # memory Windows had compressed): its memory being taken away and fetched back.
                            faults, now = getattr(held, "num_page_faults", None), time.monotonic()
                            if faults is not None:
                                before = page_faults.get(pid)
                                if before and now > before[1]:
                                    entry["page_faults_per_s"] = round((faults - before[0]) / (now - before[1]))
                                page_faults[pid] = (faults, now)
                            emulator.append(entry)
                        if cpu >= 5:
                            busy.append((cpu, name, pid, known))
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                for gone in set(processes) - set(names):
                    del processes[gone]
                top = []
                for cpu, name, pid, known in sorted(busy, key=lambda item: -item[0])[:6]:
                    try:
                        top.append({"name": name, "cpu": round(cpu, 1), "mb": round(known.memory_info().rss / 2**20)})
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        top.append({"name": name, "cpu": round(cpu, 1)})
                seen = counters.latest
                gpu: dict[str, dict] = {}
                for (pid, adapter), load in sorted(seen.get("engines", {}).items(), key=lambda item: -item[1]):
                    entry = gpu.setdefault(adapter, {"load": 0.0, "mb": seen.get("adapters", {}).get(adapter), "users": []})
                    entry["load"] = round(entry["load"] + load, 1)
                    if len(entry["users"]) < 4 and load >= 1:
                        entry["users"].append({"name": names.get(pid, str(pid)), "load": round(load, 1)})
                record = {
                    "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "cpu": round(statistics.fmean(cores), 1),
                    "cores": len(cores), "cores_physical": physical,
                    "cores_busy": sum(1 for value in cores if value >= 50),
                    "cores_parked": seen.get("parked"),
                    "memory": {"available_mb": round(memory.available / 2**20), "used_percent": memory.percent,
                               "pagefile_mb": round(swap.used / 2**20), "hard_faults_per_s": seen.get("faults")},
                    "top": top, "emulator": emulator, "gpu": gpu,
                }
                if count % 15 == 1:                                      # who holds the memory, now and then
                    holders = []
                    for process in processes.values():
                        try:
                            holders.append((process.memory_info().rss, process.name()))
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            continue
                    grouped: dict[str, int] = {}
                    for size, name in holders:
                        grouped[name] = grouped.get(name, 0) + size
                    record["memory"]["holders"] = [{"name": name, "mb": round(size / 2**20)} for name, size in
                                                   sorted(grouped.items(), key=lambda item: -item[1])[:8]]
                if serial and adb and time.monotonic() - last_guest >= 10:
                    last_guest = time.monotonic()
                    guest = _guest(adb, serial)
                    if guest:
                        ticks = guest.pop("ticks")
                        if last_ticks:
                            delta = [b - a for a, b in zip(last_ticks, ticks)]
                            total = sum(delta) or 1
                            guest.update(busy_percent=round(100 * (total - delta[3] - delta[4]) / total, 1),
                                         steal_percent=round(100 * delta[7] / total, 1))
                        last_ticks = ticks
                        record["guest"] = guest
                handle.write(json.dumps(record) + "\n")
                handle.flush()
    finally:
        counters.stop()


class Sampler:
    """``with Sampler(path, serial=..., adb=...):`` samples in a thread for the length of the block."""

    def __init__(self, out: Path, interval: float = 2.0, serial: str | None = None, adb: str | None = None):
        self.out, self._stop = Path(out), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(interval, serial, adb), daemon=True)

    def _run(self, interval, serial, adb) -> None:
        try:
            sample_loop(self.out, interval, serial, adb, self._stop)
        except Exception as error:                                      # never the measurement's problem
            print(f"hostload: sampling stopped: {type(error).__name__}: {error}", file=sys.stderr)

    def __enter__(self) -> "Sampler":
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        self._stop.set()
        self._thread.join(timeout=15)


def load(path: Path, since: str | None = None, until: str | None = None) -> list[dict]:
    records = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if (since is None or record["time"] >= since) and (until is None or record["time"] <= until):
                records.append(record)
    except OSError:
        pass
    return records


def summary(records: list[dict]) -> dict:
    """The samples of one stretch of time in a few numbers, for a report."""
    if not records:
        return {"samples": 0}

    def series(pick) -> list[float]:
        return [value for value in (pick(record) for record in records) if value is not None]

    def spread(values: list[float]) -> dict | None:
        if not values:
            return None
        ordered = sorted(values)
        return {"median": round(statistics.median(ordered), 1), "p95": round(ordered[int(0.95 * (len(ordered) - 1))], 1),
                "max": round(ordered[-1], 1)}

    others: dict[str, list[float]] = {}
    for record in records:
        for process in record.get("top", []):
            if not _is_emulator(process["name"]):
                others.setdefault(process["name"], []).append(process["cpu"])
    gpu: dict[str, dict] = {}
    for record in records:
        for adapter, entry in record.get("gpu", {}).items():
            total = gpu.setdefault(adapter, {"load": [], "users": {}, "mb": entry.get("mb")})
            total["load"].append(entry["load"])
            for user in entry.get("users", []):
                total["users"].setdefault(user["name"], []).append(user["load"])
    return {
        "samples": len(records), "from": records[0]["time"], "to": records[-1]["time"], "cores": records[0].get("cores"),
        "cores_physical": records[0].get("cores_physical"),
        "cpu_percent": spread(series(lambda r: r.get("cpu"))),
        "cores_busy": spread(series(lambda r: r.get("cores_busy"))),
        "cores_parked": spread(series(lambda r: r.get("cores_parked"))),
        "memory_available_mb": spread(series(lambda r: r["memory"].get("available_mb"))),
        "pagefile_mb": spread(series(lambda r: r["memory"].get("pagefile_mb"))),
        "hard_faults_per_s": spread(series(lambda r: r["memory"].get("hard_faults_per_s"))),
        "emulator_cpu": spread(series(lambda r: sum(p["cpu"] for p in r.get("emulator", [])) if r.get("emulator") else None)),
        "emulator_memory_mb": spread(series(lambda r: sum(p["mb"] for p in r.get("emulator", [])) if r.get("emulator") else None)),
        "emulator_page_faults_per_s": spread(series(lambda r: sum(p.get("page_faults_per_s", 0) for p in r.get("emulator", []))
                                                    if any("page_faults_per_s" in p for p in r.get("emulator", [])) else None)),
        "guest_load1": spread(series(lambda r: r.get("guest", {}).get("load1"))),
        "guest_steal_percent": spread(series(lambda r: r.get("guest", {}).get("steal_percent"))),
        "other_processes": [{"name": name, "samples": len(values), "cpu_median": round(statistics.median(values), 1),
                             "cpu_max": round(max(values), 1)}
                            for name, values in sorted(others.items(), key=lambda item: -sum(item[1]))[:8]],
        # a user's typical load counts the samples it did not show up in as zero
        "gpu": {adapter: {"load": spread(total["load"]), "dedicated_mb": total["mb"],
                          "users": [{"name": name, "load_max": round(max(values), 1),
                                     "load_median": round(statistics.median(values + [0.0] * (len(total["load"]) - len(values))), 1)}
                                    for name, values in sorted(total["users"].items(), key=lambda item: -sum(item[1]))[:5]]}
                for adapter, total in gpu.items()},
    }


#: An emulator draws on the PC's graphics card. When another program keeps that card this busy
#: (a 3D game does), the emulator's frames wait for it: measured on this project's
#: emulator, the same scene ran at about 50 frames a second with the card a fifth busy and at 20
#: to 30 from the second another program took it above 85 %, with nothing else changing.
BUSY_GPU_PERCENT = 70
#: Below this much available memory, or above this many hard page faults a second, the PC is
#: short of memory: Windows is moving pages to and from disk, and whatever it pages stalls.
LOW_MEMORY_MB = 2048
MANY_HARD_FAULTS = 1000
BUSY_CPU_PERCENT = 85


def _is_emulator(name: str) -> bool:
    return any(tag in name.lower() for tag in EMULATOR_NAMES)


def pressure(digest: dict) -> list[str]:
    """Why timing measured during these samples may say more about the PC than about the game
    (empty when nothing stands out)."""
    reasons = []
    for adapter in digest.get("gpu", {}).values():
        others = [user for user in adapter.get("users", []) if not _is_emulator(user["name"])]
        taken = sum(user["load_median"] for user in others)
        if taken >= BUSY_GPU_PERCENT:
            reasons.append(f"the PC's graphics card was {taken:.0f} % busy with {others[0]['name']}: the emulator draws "
                           "on the same card and its frames wait")
    available, faults = digest.get("memory_available_mb"), digest.get("hard_faults_per_s")
    if (available and available["median"] < LOW_MEMORY_MB) or (faults and faults["median"] > MANY_HARD_FAULTS):
        reasons.append("the PC was short of memory"
                       + (f" ({available['median']:.0f} MB available" if available else " (")
                       + (f", {faults['median']:.0f} hard page faults a second, up to {faults['max']:.0f}" if faults else "")
                       + "): Windows takes memory away from programs and fetches it back, which stalls them")
    cpu, threads, cores = digest.get("cpu_percent"), digest.get("cores"), digest.get("cores_physical")
    if cpu and threads and cores and threads > cores:
        # Two threads share a core: when as many threads are busy as there are cores, every core
        # is in use and whatever comes next waits or shares one. On a processor with two threads
        # per core, "45 % busy" is that point, although it does not look like it.
        of_cores = min(100.0, cpu["median"] * threads / cores)
        if of_cores > BUSY_CPU_PERCENT:
            reasons.append(f"the PC's processor was busy ({cpu['median']:.0f} % of its {threads} threads, "
                           f"which keeps {of_cores:.0f} % of its {cores} cores in use)")
    elif cpu and cpu["median"] > BUSY_CPU_PERCENT:
        reasons.append(f"the PC's processor was busy ({cpu['median']:.0f} % of all cores)")
    return reasons


def describe(digest: dict) -> str:
    """One line for a text report."""
    if not digest.get("samples"):
        return "no samples of the PC's load"
    parts = []
    cpu, parked, cores = digest.get("cpu_percent"), digest.get("cores_parked"), digest.get("cores")
    if cpu:
        parts.append(f"processor {cpu['median']:.0f} % busy (up to {cpu['max']:.0f} %)")
    if parked and parked["max"] > 0:
        parts.append(f"{parked['median']:.0f} of {cores} cores parked by the system")
    available, faults = digest.get("memory_available_mb"), digest.get("hard_faults_per_s")
    if available:
        parts.append(f"{available['median'] / 1024:.1f} GB of memory available"
                     + (f", {faults['median']:.0f} hard page faults a second (up to {faults['max']:.0f})" if faults else ""))
    emulator, held = digest.get("emulator_cpu"), digest.get("emulator_memory_mb")
    if emulator:
        parts.append(f"the emulator used {emulator['median'] / 100:.1f} cores"
                     + (f" and had {held['median'] / 1024:.1f} GB in memory" if held else ""))
    others = [f"{p['name']} {p['cpu_median'] / 100:.1f} cores" for p in digest.get("other_processes", [])
              if p["name"] != "System Idle Process" and p["samples"] >= digest["samples"] / 4][:3]
    if others:
        parts.append("busiest besides it: " + ", ".join(others))
    for adapter in digest.get("gpu", {}).values():
        users = [f"{user['name']} {user['load_median']:.0f} %" for user in adapter.get("users", [])[:3]]
        if adapter.get("load") and adapter["load"]["median"] >= 5:
            parts.append(f"graphics card {adapter['load']['median']:.0f} % busy ({', '.join(users)})")
    return "; ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.hostload", description="Sample what the PC and the emulator are busy with.")
    parser.add_argument("--out", type=Path, help="file to append the samples to (JSON lines)")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--serial", help="also sample this device's load through adb")
    parser.add_argument("--summary", type=Path, help="print the summary of a file of samples and exit")
    parser.add_argument("--since", help="with --summary: from this time on (2026-12-05T18:40:00)")
    parser.add_argument("--until", help="with --summary: up to this time")
    args = parser.parse_args(argv)
    if args.summary:
        print(json.dumps(summary(load(args.summary, args.since, args.until)), indent=1))
        return 0
    if not args.out:
        parser.error("--out or --summary is needed")
    adb = None
    if args.serial:
        from .device import Device
        adb = str(Device.pick().sdk.adb)
    try:
        sample_loop(args.out, args.interval, args.serial, adb)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
