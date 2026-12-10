# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prove the one-command build on a clean checkout: clone the repository, build there, keep the log.

    python -m k2c cleanbuild [--abi arm64-v8a] [--relay wss://…] [--keep]
    python -m k2c cleanbuild --target web [--relay wss://…] [--keep]

The current commit is cloned into ``work/cleanbuild/<commit>`` (nothing but tracked files gets
there), ``python -m k2c build`` is run in the clone with empty work folders, and the log, the
build report and the outcome are written to ``work/reports/clean-build/`` (``clean-build-web/``
for the browser build). The APK, or the browser build's folder, is moved to this checkout's
``dist/`` and the clone is removed afterwards unless ``--keep`` is given.

What the clone still shares with this machine is what a new user would install once: the
Unity editor (with its WebGL module for the browser build), the Android SDK and NDK, the Steam
library with the game, and the per-user folder with the Python environment and the signing key.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from .androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "work" / "reports" / "clean-build"
WEB_REPORTS = ROOT / "work" / "reports" / "clean-build-web"
#: What of this shell's K2C_* settings the build in the clone still sees: where the tools are.
KEPT_SETTINGS = ("K2C_HOME", "K2C_UNITY_EDITOR", "K2C_UNITY_WEBGL")


def _git(*args: str, cwd: Path = ROOT) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise ToolError(f"git {' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _remove(folder: Path) -> None:
    def writable(function, path, _):
        os.chmod(path, stat.S_IWRITE)
        function(path)
    shutil.rmtree(folder, onerror=writable)


def build_command(target: str, abi: str, relay: str | None) -> tuple[list[str], str]:
    """The build's arguments after ``python -m k2c`` and the command as a user types it."""
    arguments = ["build"]
    if target == "web":
        arguments += ["--target", "web"]
    elif abi != "arm64-v8a":
        arguments += ["--abi", abi]
    if relay:
        arguments += ["--relay", relay]
    return arguments, "python -m k2c " + " ".join(arguments)


def keep_web_build(clone: Path, root: Path, keep: bool) -> dict:
    """The browser build a clone made: its report, with the folder moved into ``root``'s ``dist/``
    (in place of an older one) unless the clone is kept."""
    report_path = clone / "dist" / "web.json"
    built = clone / "dist" / "web"
    if not report_path.is_file() or not (built / "k2c-build.json").is_file():
        raise ToolError(f"the build in the clone left no browser build in {built}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if keep:
        return report
    target = root / "dist" / "web"
    target.parent.mkdir(parents=True, exist_ok=True)
    # A page server or a test may be reading the older build at this moment: its open files
    # cannot be deleted on Windows until they are closed, so this waits for them a little.
    for attempt in range(45):
        if not target.exists():
            break
        try:
            _remove(target)
        except OSError as error:
            if attempt == 44:
                raise ToolError(f"the older build in {target} is in use and could not be replaced ({error}); "
                                f"the new one is in {built}") from error
            time.sleep(2)
    shutil.move(str(built), str(target))
    report["out"] = str(target)
    (target.parent / "web.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def run(abi: str = "arm64-v8a", relay: str | None = None, keep: bool = False, say=print,
        target: str = "android") -> dict:
    commit = _git("rev-parse", "--short", "HEAD")
    dirty = _git("status", "--porcelain", "--untracked-files=no")
    if dirty:
        say("cleanbuild: this checkout has uncommitted changes; the clone gets the last commit, not them")
    clone = ROOT / "work" / "cleanbuild" / commit
    if clone.exists():
        _remove(clone)
    clone.parent.mkdir(parents=True, exist_ok=True)
    _git("clone", "--quiet", "--no-hardlinks", str(ROOT), str(clone))
    tracked = len(_git("ls-files", cwd=clone).splitlines())
    say(f"cleanbuild: cloned commit {commit} into {clone} ({tracked} tracked files, nothing else)")

    arguments, shown = build_command(target, abi, relay)
    command = [sys.executable, "-m", "k2c", *arguments]
    reports_dir = WEB_REPORTS if target == "web" else REPORTS
    reports_dir.mkdir(parents=True, exist_ok=True)
    log_path = reports_dir / "build.log"
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("K2C_")
                   or key.upper() in KEPT_SETTINGS}
    environment["PYTHONUNBUFFERED"] = "1"
    started = time.monotonic()
    with open(log_path, "w", encoding="utf-8") as log:
        log.write(f"$ git clone <repository> && cd <clone>   # commit {commit}, {tracked} tracked files\n$ {shown}\n")
        log.flush()
        proc = subprocess.Popen(command, cwd=clone, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        for line in proc.stdout:
            log.write(line)
            log.flush()
            say(line.rstrip())
        code = proc.wait()
        seconds = round(time.monotonic() - started, 1)
        log.write(f"# exit code {code}, {seconds:.0f} s\n")
    outcome: dict = {"ok": False, "commit": commit, "command": shown, "seconds": seconds, "exit_code": code,
                     "tracked_files": tracked, "finished": time.strftime("%Y-%m-%dT%H:%M:%S"), "log": str(log_path)}
    reports = sorted((clone / "dist").glob("*.json")) if (clone / "dist").is_dir() else []
    if code == 0 and target == "web":
        outcome.update(ok=True, report=keep_web_build(clone, ROOT, keep))
    elif code == 0 and reports:
        report = json.loads(reports[-1].read_text(encoding="utf-8"))
        apk = Path(report["apk"])
        target = ROOT / "dist" / apk.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not keep:
            target.unlink(missing_ok=True)
            shutil.move(str(apk), str(target))
            shutil.copy2(reports[-1], target.with_suffix(".json"))
            report["apk"] = str(target)
        outcome.update(ok=True, report=report)
    (reports_dir / "build.json").write_text(json.dumps(outcome, indent=2) + "\n", encoding="utf-8")
    if not keep:
        _remove(clone)
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c cleanbuild", description=__doc__.splitlines()[0])
    parser.add_argument("--target", default="android", choices=("android", "web"),
                        help="what to build in the clone (default: the Android app)")
    parser.add_argument("--abi", default="arm64-v8a", choices=("arm64-v8a", "x86_64"))
    parser.add_argument("--relay", help="relay address to bake in (passed to the build)")
    parser.add_argument("--keep", action="store_true", help="keep the clone and leave what was built in it")
    args = parser.parse_args(argv)
    try:
        outcome = run(args.abi, args.relay, args.keep, target=args.target)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if outcome["ok"]:
        built = outcome["report"]["out" if args.target == "web" else "apk"]
        print(f"cleanbuild: built from a fresh clone in {outcome['seconds'] / 60:.1f} min: {built}; "
              f"log {outcome['log']}")
        return 0
    print(f"cleanbuild: the build in the fresh clone failed (exit {outcome['exit_code']}); log {outcome['log']}",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
