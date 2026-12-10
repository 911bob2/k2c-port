# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test runner: one command for every suite.

    python -m k2c test            # everything that can run in the current environment
    python -m k2c test unit       # one suite (or several)
    python -m k2c test --failed   # only the suites that have not passed in the recorded run
    python -m k2c test --list

A suite is a callable returning (passed, summary). Suites that need something the machine
does not have (a device, built artifacts, Docker) report SKIPPED with the reason; with
--strict a skip counts as a failure, which is how the final full run is made.

The outcome of every suite is written to ``work/reports/test-run.json`` as soon as the suite
ends, with the time and the commit it ran at. A run of everything starts that record anew;
naming suites, or ``--failed``, replaces only the entries of the suites that run now and keeps
the others. So a long run that failed in one place, or was stopped, is completed by running
what is missing, not by running everything again; the record says when and at which commit each
suite ran, and ``python -m k2c report`` quotes it.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIPPED"


@dataclass
class Result:
    name: str
    status: str
    summary: str
    seconds: float
    started: str = ""
    commit: str = ""
    uncommitted_changes: bool = False
    strict: bool = False

    def entry(self) -> dict:
        return {"name": self.name, "status": self.status, "summary": self.summary, "seconds": round(self.seconds, 1),
                "started": self.started, "commit": self.commit, "uncommitted_changes": self.uncommitted_changes,
                "strict": self.strict}


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 3600) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=cwd or ROOT, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr)


def suite_guard() -> tuple[str, str]:
    code, output = _run([sys.executable, "-m", "k2c", "guard", "--tracked"])
    return (PASS if code == 0 else FAIL), output.strip().splitlines()[-1] if output.strip() else ""


def suite_unit() -> tuple[str, str]:
    code, output = _run([sys.executable, "-m", "unittest", "discover", "-s", "tests/unit", "-t", "."])
    tail = [line for line in output.strip().splitlines() if line.strip()]
    summary = "; ".join(tail[-3:]) if tail else "no output"
    return (PASS if code == 0 else FAIL), summary


SUITES: dict[str, Callable[[], tuple[str, str]]] = {
    "guard": suite_guard,
    "unit": suite_unit,
}
#: Suites that drive a phone or emulator: each holds the device it picks while it runs.
DEVICE_SUITES = ("saves", "device", "device-soak", "device-extras", "device-coop", "bench", "web-android")


def register(name: str, suite: Callable[[], tuple[str, str]]) -> None:
    SUITES[name] = suite


def _load_optional_suites() -> None:
    """Later suites live in their own modules and register themselves when present."""
    for module in ("k2c.suites.backend", "k2c.suites.integration", "k2c.suites.rig", "k2c.suites.saves",
                   "k2c.suites.multiplayer", "k2c.suites.extras", "k2c.suites.device", "k2c.suites.devicecoop",
                   "k2c.suites.bench", "k2c.suites.rtc", "k2c.suites.devicertc",
                   "k2c.suites.nat", "k2c.suites.web"):
        try:
            __import__(module)
        except ModuleNotFoundError as error:
            if error.name and not error.name.startswith("k2c.suites"):
                raise


RECORD = ROOT / "work" / "reports" / "test-run.json"


def _git_state() -> tuple[str, bool]:
    """The short commit of the checkout and whether tracked files differ from it."""
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                                capture_output=True, text=True).stdout.strip())
    return head, dirty


def load_record(path: Path | None = None) -> dict | None:
    """The recorded run, or None when there is none (or it cannot be read)."""
    import json
    try:
        record = json.loads((path or RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and isinstance(record.get("suites"), list) else None


def merge_record(record: dict | None, entries: list[dict], known: list[str], fresh: bool) -> dict:
    """The record with ``entries`` (suites that ran now) put in: a ``fresh`` run starts it anew,
    otherwise the entries replace those of the same suites and the others are kept. Suites are
    listed in the runner's order (``known``); entries of suites that no longer exist are dropped.

    ``passed`` is the strict view of the whole record: every known suite has an entry, each ran
    with --strict and passed. ``commit`` and ``uncommitted_changes`` describe the record as a
    whole: the one commit every suite ran at (else "mixed", with all of them in ``commits``).
    """
    by_name = {} if fresh or not record else {entry["name"]: entry for entry in record.get("suites", [])}
    for entry in entries:
        by_name[entry["name"]] = entry
    suites = [by_name[name] for name in known if name in by_name]
    commits = sorted({entry.get("commit", "") for entry in suites})
    complete = all(name in by_name for name in known)
    strict = bool(suites) and all(entry.get("strict") for entry in suites)
    return {
        "started": min((entry.get("started", "") for entry in suites), default=""),
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "commit": commits[0] if len(commits) == 1 else "mixed", "commits": commits,
        "uncommitted_changes": any(entry.get("uncommitted_changes") for entry in suites),
        "strict": strict, "all_suites": complete,
        "passed": complete and strict and all(entry["status"] == PASS for entry in suites),
        "suites": suites,
    }


def not_passed(record: dict | None, known: list[str]) -> list[str]:
    """The suites to run for ``--failed``: those without a PASS in the record, in the runner's order."""
    passed = {entry["name"] for entry in (record or {}).get("suites", []) if entry.get("status") == PASS}
    return [name for name in known if name not in passed]


def _write_record(record: dict, path: Path | None = None) -> None:
    import json
    path = path or RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def kept_copy(record: dict, folder: Path | None = None) -> Path:
    """Where a finished run of every suite is kept: named by when it ended and its commit."""
    stamp = "".join(character for character in record.get("finished", "") if character.isdigit()) or "undated"
    commit = record.get("commit") or "unknown"
    return (folder or RECORD.parent / "runs") / f"test-run-{stamp}-{commit}.json"


def _line(entry: dict, note: str = "") -> str:
    return f"[{entry['status']:7s}] {entry['name']:17s} {entry['seconds']:7.1f}s  {note}{entry['summary']}"


def main(argv: list[str] | None = None) -> int:
    # The data conversion tests need the same packages as the build; run inside that environment.
    from .env import ensure_python_packages
    ensure_python_packages("test", sys.argv[2:] if argv is None else list(argv))
    _load_optional_suites()
    parser = argparse.ArgumentParser(prog="k2c test", description=__doc__.splitlines()[0])
    parser.add_argument("suites", nargs="*", help="suites to run (default: all)")
    parser.add_argument("--list", action="store_true", help="list the suites and exit")
    parser.add_argument("--strict", action="store_true", help="treat a skipped suite as a failure")
    parser.add_argument("--failed", action="store_true",
                        help="run only the suites that have not passed in the recorded run (failed, skipped or not "
                             "reached); the others keep their recorded result")
    parser.add_argument("--no-record", action="store_true",
                        help="leave the recorded run as it is (for an experiment, such as another build on the device)")
    args = parser.parse_args(argv)

    known = list(SUITES)
    if args.list:
        print("\n".join(known))
        return 0
    unknown = [name for name in args.suites if name not in SUITES]
    if unknown:
        parser.error(f"unknown suite(s): {', '.join(unknown)}; known: {', '.join(SUITES)}")
    if args.failed and args.suites:
        parser.error("--failed chooses the suites itself; name suites or use --failed, not both")
    if args.no_record and not args.suites:
        parser.error("--no-record is for named suites; a run of everything, or of what failed, is the record")

    record = load_record()
    fresh = not args.suites and not args.failed          # a run of everything starts the record anew
    if args.failed:
        if record is None:
            parser.error("there is no recorded run to complete; run `python -m k2c test` first")
        names = not_passed(record, known)
        kept = [entry for entry in record["suites"] if entry["name"] in known and entry["name"] not in names]
        for entry in kept:
            print(_line(entry, f"(recorded {entry.get('started', '?')} at {entry.get('commit', '?')}) "), flush=True)
    else:
        names = args.suites or known

    results: list[Result] = []
    for name in names:
        commit, dirty = _git_state()
        started, start = time.strftime("%Y-%m-%dT%H:%M:%S"), time.monotonic()
        try:
            if name in DEVICE_SUITES:
                # Two runs on one phone or emulator undo each other, so a suite that drives a
                # device holds it (k2c/devicelock.py); another checkout's run waits its turn.
                from . import devicelock
                with devicelock.the_picked_device(f"the {name} suite", say=lambda text: print(text, flush=True)):
                    status, summary = SUITES[name]()
            else:
                status, summary = SUITES[name]()
        except Exception as error:  # a crashing suite is a failing suite
            status, summary = FAIL, f"{type(error).__name__}: {error}"
        results.append(Result(name, status, summary, time.monotonic() - start, started, commit, dirty, args.strict))
        print(_line(results[-1].entry()), flush=True)
        # Written after every suite: a run that is stopped keeps what it has done.
        record = merge_record(record, [results[-1].entry()], known, fresh and len(results) == 1)
        if not args.no_record:
            _write_record(record)

    if record is None:                                   # nothing to run and nothing recorded
        record = merge_record(None, [], known, True)
    whole = fresh or args.failed
    if whole and results and record.get("all_suites"):
        # A finished run of everything is kept under its own name: a later run of one suite
        # changes test-run.json, and the report of what passed together must not go with it.
        _write_record(record, kept_copy(record))
    considered = record["suites"] if whole else [result.entry() for result in results]
    counts = {status: sum(1 for entry in considered if entry["status"] == status) for status in (PASS, FAIL, SKIP)}
    failed = [entry for entry in considered if entry["status"] == FAIL or (args.strict and entry["status"] == SKIP)]
    missing = [name for name in known if name not in {entry["name"] for entry in record["suites"]}] if whole else []
    print(f"\n{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped"
          + (" (strict: skips count as failures)" if args.strict else "")
          + (f"; not run: {', '.join(missing)}" if missing else ""))
    if whole and len(record.get("commits", [])) > 1:
        print(f"the recorded suites ran at different commits: {', '.join(record['commits'])}")
    if failed and not args.failed:
        print("to repeat only what did not pass: python -m k2c test --failed" + (" --strict" if args.strict else ""))
    return 1 if failed or missing else 0


if __name__ == "__main__":
    sys.exit(main())
