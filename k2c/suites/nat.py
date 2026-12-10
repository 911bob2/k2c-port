# SPDX-License-Identifier: AGPL-3.0-or-later
"""The direct path behind emulated NATs (experiment E5 of docs/research/direct-path.md, T3).

``nat``  Two ends of the native library (tests/rtc, mode ``nat``), each bound to its own loopback
         address behind its own NAT of the user-space emulator (k2c/natlab.py), which is also their
         STUN server; host candidates are removed from both descriptions, so only server-reflexive
         and peer-reflexive candidates can connect.

         - The matrix: every ordered pair of full-cone, address-restricted, port-restricted and
           symmetric (end a offers, end b answers). Per cell: open or not, the time to open, the
           selected pair of each end, and 1 MiB echoed with every message compared. A cell passes
           when it matches the theory of direct-path.md 7.1 (everything connects except symmetric
           with symmetric and symmetric with port-restricted, either way round); a cell that cannot
           connect is given 60 s, so the library's own verdict and its time are recorded too.
         - Faults on an open connection (both port-restricted): a silent blackhole both ways with
           the channel idle and with data flowing (how long until each end notices), and 10 MiB one
           way at 2 % loss and 80 ms +- 20 ms delay each way (every message compared).

         Cells run up to 6 at once (each with its own emulator and address block); the lossy
         transfer runs alone. Report: work/reports/nat.json; the program's output:
         work/rtc/nat-output.txt. Skips when the Windows library has not been built or .NET is
         missing.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import natlab, rtc
from ..testing import FAIL, PASS, ROOT, SKIP, register

REPORT = ROOT / "work" / "reports" / "nat.json"
LOG = ROOT / "work" / "rtc" / "nat-output.txt"
TYPES = ("full-cone", "address-restricted", "port-restricted", "symmetric")
#: Pairs that STUN alone cannot connect (direct-path.md 7.1).
NO_PATH = {("port-restricted", "symmetric"), ("symmetric", "port-restricted"), ("symmetric", "symmetric")}
OPEN_LIMIT = 60
WORKERS = 6


def expected(a: str, b: str) -> bool:
    return (a, b) not in NO_PATH


class Run:
    """One emulator and one test program; the steps of a job."""

    def __init__(self, argv: list[str], env: dict, sides: dict, block: int):
        self.lab = natlab.NatLab(sides, block=block, control=("127.0.0.1", 0), seed=block).start()
        try:
            info = self.lab.info()["sides"]
            self.control = natlab.Control(self.lab.control_address)
            self.proc = subprocess.Popen(argv + ["nat", self.lab.stun_url, info["a"]["bind"], self.lab.stun_url,
                                                 info["b"]["bind"], str(OPEN_LIMIT)],
                                         cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, bufsize=1)
        except BaseException:
            self.lab.stop()
            raise
        self.lines = rtc._Lines(self.proc.stdout)

    def step(self, name: str, timeout: float, command: str | None = None) -> tuple[dict | None, str]:
        """Send ``command`` (if any) and wait for "ok <name>" / "FAIL <name>"; returns the step's
        "nat" event (or None) and its ok/FAIL line."""
        if command is not None:
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.flush()
        event = None
        deadline = time.monotonic() + timeout
        while True:
            line = self.lines.next(max(0.1, deadline - time.monotonic()), f"the end of {name}")
            if line.startswith("nat "):
                event = json.loads(line[4:])
            elif line.startswith(("ok " + name, "FAIL ")):
                return event, line

    def close(self) -> list[str]:
        try:
            self.control.close()
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.write("quit\n")
                    self.proc.stdin.close()
                except OSError:
                    pass
                try:
                    self.proc.wait(20)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(10)
            while True:
                try:
                    self.lines.next(0.2, "the rest")
                except rtc.ToolError:
                    break
        finally:
            self.lab.stop()
        return self.lines.seen


def _pair_kinds(pair: str | None) -> str | None:
    """'srflx|prflx' from a selected pair 'a=candidate:... typ srflx ...|a=candidate:... typ prflx'."""
    if not pair:
        return None
    kinds = []
    for side in pair.split("|"):
        words = side.split()
        kinds.append(words[words.index("typ") + 1] if "typ" in words else "?")
    return "|".join(kinds)


def cell(argv: list[str], env: dict, a: str, b: str, block: int) -> dict:
    record = {"job": "matrix", "a": a, "b": b, "expected_open": expected(a, b)}
    run = Run(argv, env, {"a": a, "b": b}, block)
    try:
        opened, line = run.step("nat-open", OPEN_LIMIT + 90)
        record["open_line"] = line
        if opened:
            record.update(open=opened["open"], open_s=opened["seconds"], a_end=opened["a"], b_end=opened["b"],
                          candidates_a=opened["candidates_a"], candidates_b=opened["candidates_b"],
                          pair_a=_pair_kinds(opened["a"]["pair"]), pair_b=_pair_kinds(opened["b"]["pair"]))
        if opened and opened["open"]:
            echo, line = run.step("nat-echo", 90, "echo 1 60")
            record["echo_line"] = line
            record["echo"] = echo
            record["echo_ok"] = bool(echo and line.startswith("ok") and echo["mismatches"] == 0
                                     and echo["checksum_sent"] == echo["checksum_echoed"])
        record["links"] = {name: {k: v for k, v in link.items() if k in ("packets", "filtered", "delivered")}
                           for name, link in run.lab.status()["links"].items()}
    except Exception as error:  # noqa: BLE001 - reported per cell
        record["error"] = f"{type(error).__name__}: {error}"
    finally:
        record["output"] = run.close()
    record["passed"] = ("error" not in record and record.get("open") == record["expected_open"]
                        and (not record.get("open") or record.get("echo_ok", False)))
    return record


def blackhole(argv: list[str], env: dict, mode: str, block: int) -> dict:
    record = {"job": f"blackhole-{mode}", "a": "port-restricted", "b": "port-restricted"}
    run = Run(argv, env, {"a": "port-restricted", "b": "port-restricted"}, block)
    try:
        opened, line = run.step("nat-open", OPEN_LIMIT + 90)
        if not (opened and opened["open"]):
            raise RuntimeError("did not open: " + line)
        echo, line = run.step("nat-echo", 90, "echo 1 60")
        if not line.startswith("ok"):
            raise RuntimeError(line)
        run.control.call("link", **{"from": "a", "to": "b", "blackhole": True, "both": True})
        watched, line = run.step("nat-watch", 120, f"watch 90 {mode}")
        record.update(watch=watched, watch_line=line)
        record["passed"] = bool(watched and line.startswith("ok") and watched["a"]["closed"] is not None
                                and watched["b"]["closed"] is not None)
        record["links"] = {name: {k: v for k, v in link.items() if k in ("packets", "blackholed", "delivered")}
                           for name, link in run.lab.status()["links"].items()}
    except Exception as error:  # noqa: BLE001
        record.update(passed=False, error=f"{type(error).__name__}: {error}")
    finally:
        record["output"] = run.close()
    return record


def lossy(argv: list[str], env: dict, block: int, mib: int = 10) -> dict:
    conditions = {"loss": 0.02, "delay_ms": 80, "jitter_ms": 20}
    record = {"job": "lossy", "a": "port-restricted", "b": "port-restricted", "conditions": conditions, "mib": mib}
    run = Run(argv, env, {"a": "port-restricted", "b": "port-restricted"}, block)
    try:
        opened, line = run.step("nat-open", OPEN_LIMIT + 90)
        if not (opened and opened["open"]):
            raise RuntimeError("did not open: " + line)
        run.control.call("link", **{"from": "a", "to": "b", "both": True}, **conditions)
        sent, line = run.step("nat-send", 420, f"send {mib} 400")
        record.update(send=sent, send_line=line)
        record["passed"] = bool(sent and line.startswith("ok") and sent["mismatches"] == 0
                                and sent["checksum_sent"] == sent["checksum_received"])
        record["links"] = {name: {k: v for k, v in link.items() if k in ("packets", "lost", "delivered", "queue_full")}
                           for name, link in run.lab.status()["links"].items()}
    except Exception as error:  # noqa: BLE001
        record.update(passed=False, error=f"{type(error).__name__}: {error}")
    finally:
        record["output"] = run.close()
    return record


def _short(name: str) -> str:
    return {"full-cone": "FC", "address-restricted": "AR", "port-restricted": "PR", "symmetric": "SYM"}[name]


def table(records: list[dict]) -> str:
    """The matrix as text: rows a (offers), columns b (answers)."""
    by = {(r["a"], r["b"]): r for r in records if r["job"] == "matrix"}
    lines = ["a \\ b    " + "".join(f"{_short(t):>26s}" for t in TYPES)]
    for a in TYPES:
        cells = []
        for b in TYPES:
            r = by.get((a, b))
            if r is None:
                cells.append("-")
            elif r.get("open"):
                cells.append(f"yes {r['open_s'] * 1000:.0f} ms {r.get('pair_a') or ''}")
            else:
                times = [(r.get(end) or {}).get("closed_s") for end in ("a_end", "b_end")]
                cells.append("no (failed " + "/".join("-" if t is None else f"{t:.1f}" for t in times) + " s)")
            if r is not None and not r["passed"]:
                cells[-1] = "!" + cells[-1]
        lines.append(f"{_short(a):9s}" + "".join(f"{c:>26s}" for c in cells))
    return "\n".join(lines)


def suite_nat() -> tuple[str, str]:
    library = rtc.built_library("windows-x64") if os.name == "nt" else None
    if library is None:
        return SKIP, ("k2c_rtc.dll has not been built (python -m k2c rtc build --target windows-x64)"
                      if os.name == "nt" else "the desktop library is only built for Windows")
    if shutil.which("dotnet") is None:
        return SKIP, ".NET SDK not installed"
    try:
        argv = rtc.build_test_program()
    except rtc.ToolError as error:
        return FAIL, str(error)
    env = dict(os.environ, K2C_RTC_LIBRARY=str(library))
    started = time.monotonic()
    blocks = iter(range(1, 200))
    lock = threading.Lock()

    def block() -> int:
        with lock:
            return next(blocks)

    # The slow jobs (cells that cannot connect, blackholes) first, so that they overlap.
    jobs = [lambda a=a, b=b: cell(argv, env, a, b, block()) for a, b in sorted(NO_PATH)]
    jobs += [lambda mode=mode: blackhole(argv, env, mode, block()) for mode in ("idle", "busy")]
    jobs += [lambda a=a, b=b: cell(argv, env, a, b, block()) for a in TYPES for b in TYPES if (a, b) not in NO_PATH]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        records = list(pool.map(lambda job: job(), jobs))
    records.append(lossy(argv, env, block()))
    seconds = time.monotonic() - started

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps({"seconds": round(seconds, 1), "records": records}, indent=2) + "\n", encoding="utf-8")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    text = [table(records), ""]
    for record in records:
        text.append(f"== {record['job']} {record['a']} / {record['b']}: {'passed' if record.get('passed') else 'FAILED'}"
                    + (f" ({record['error']})" if record.get("error") else ""))
        text += record.get("output", [])
    LOG.write_text("\n".join(text) + "\n", encoding="utf-8")

    matrix = [r for r in records if r["job"] == "matrix"]
    faults = {r["job"]: r for r in records if r["job"] != "matrix"}
    failed = [f"{r['job']} {r['a']}/{r['b']}" + (f": {r['error']}" if r.get("error") else "")
              for r in records if not r.get("passed")]
    opened = sum(1 for r in matrix if r.get("open"))
    numbers = []
    for mode in ("idle", "busy"):
        watched = (faults.get(f"blackhole-{mode}") or {}).get("watch") or {}
        a_end, b_end = watched.get("a") or {}, watched.get("b") or {}
        if a_end.get("closed_s") is not None and b_end.get("closed_s") is not None:
            numbers.append(f"blackhole {mode}: closed after {a_end['closed_s']:.1f}/{b_end['closed_s']:.1f} s")
    sent = (faults.get("lossy") or {}).get("send")
    if sent:
        numbers.append(f"10 MiB at 2% loss, 80+-20 ms: {sent['seconds']:.1f} s ({sent['mib_s']:.2f} MiB/s)")
    summary = (f"matrix: {opened}/16 open, {sum(1 for r in matrix if r.get('passed'))}/16 as theory; "
               + "; ".join(numbers) + f"; {seconds:.0f} s; report {REPORT}")
    if failed:
        return FAIL, f"{len(failed)} failed: " + " | ".join(failed)[:600] + f" -- {summary} (output: {LOG})"
    return PASS, summary


register("nat", suite_nat)
