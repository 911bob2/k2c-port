# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verification report: every acceptance item of the project mapped to the evidence on disk.

    python -m k2c report [--out FILE]

Nothing is measured here. The report only reads what the other commands left behind in
``work/reports/``, ``work/multiplayer/`` and ``dist/`` and says, per item, whether that evidence
proves the item, and if not, what is missing. An item counts as proven only when its evidence
exists, passed, and was produced the way the item asks (for example on a physical device where
the item says so).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "work" / "reports"

PROVEN, PARTIAL, MISSING = "PROVEN", "PARTLY PROVEN", "NOT PROVEN"


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _newest(pattern: str, base: Path = REPORTS) -> Path | None:
    found = sorted(base.glob(pattern), key=lambda path: path.stat().st_mtime)
    return found[-1] if found else None


def _relative(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _suites(run: dict | None) -> dict[str, dict]:
    return {suite["name"]: suite for suite in (run or {}).get("suites", [])}


def _device_reports(kind: str) -> list[tuple[Path, dict]]:
    """Reports of one kind (``device`` or ``bench``), physical devices first, newest first."""
    name = "report.json" if kind == "device" else "bench.json"
    reports = []
    for path in REPORTS.glob(f"{kind}-*/{name}"):
        data = _load(path)
        if data:
            reports.append((path, data))
    reports.sort(key=lambda item: (bool(item[1].get("device", {}).get("emulator", True)), -item[0].stat().st_mtime))
    return reports


def _describe(device: dict) -> str:
    kind = "emulator" if device.get("emulator", True) else "physical device"
    return f"{device.get('model') or device.get('serial')} (Android {device.get('android')}, {kind})"


def item_build() -> dict:
    lines, status = [], MISSING
    clean = _load(REPORTS / "clean-build" / "build.json")
    if clean and clean.get("ok"):
        report = clean.get("report", {})
        status = PROVEN
        lines.append(f"fresh clone of commit {clean.get('commit')} built with `{clean.get('command')}` in "
                     f"{clean.get('seconds', 0) / 60:.1f} min: {Path(report.get('apk', '?')).name}, "
                     f"{report.get('bytes', 0) / 2**30:.2f} GiB, {'; '.join(report.get('signature_schemes', []))}")
        lines.append(f"log: {_relative(REPORTS / 'clean-build' / 'build.log')}")
    else:
        local = _newest("*.json", ROOT / "dist")
        if local and _load(local):
            lines.append(f"a build exists in this checkout ({_relative(local)}), but no build from a fresh clone is recorded")
        lines.append("missing: `python -m k2c cleanbuild` (clones the repository and runs the one build command there)")
    return {"status": status, "lines": lines}


DEVICE_PARTS = ("play", "soak", "extras")
DEVICE_SUITES = {"play": "device", "soak": "device-soak", "extras": "device-extras"}


def _device_runs() -> list[dict]:
    """The device run of each device, put together from the reports of its parts (the suites
    ``device``, ``device-soak`` and ``device-extras`` write one each; a report of
    ``python -m k2c devicetest`` holds every part). Per part the newest report counts.
    Physical devices first, then the most recently tested."""
    by_serial: dict[str, dict] = {}
    for path in REPORTS.glob("device-*/report.json"):
        data = _load(path)
        # Other device suites write report.json into device-<what>-<serial> folders too
        # (device-rtc, and device-cloud in older runs); a device run names its parts, or is an early one with a soak.
        if not data or ("parts" not in data and "soak" not in data):
            continue
        device = data.get("device", {})
        serial = device.get("serial") or path.parent.name
        run = by_serial.setdefault(serial, {"device": device, "parts": {}, "newest": 0.0})
        modified = path.stat().st_mtime
        # Reports written before the run had parts hold the campaign and the soak.
        for part in data.get("parts") or ["play", "soak"]:
            known = run["parts"].get(part)
            if known is None or modified > known[0].stat().st_mtime:
                run["parts"][part] = (path, data)
        if modified > run["newest"]:
            run["newest"], run["device"] = modified, device
    return sorted(by_serial.values(), key=lambda run: (bool(run["device"].get("emulator", True)), -run["newest"]))


def item_device() -> dict:
    runs = _device_runs()
    if not runs:
        return {"status": MISSING, "lines": ["missing: `python -m k2c test device device-soak` on a connected device"]}
    run = runs[0]
    device, parts = run["device"], run["parts"]
    lines, shown, failed = [_describe(device) + ":"], set(), False
    for part in DEVICE_PARTS:
        if part not in parts or parts[part][0] in shown:
            continue
        path, data = parts[part]
        shown.add(path)
        held = [name for name in DEVICE_PARTS if parts.get(name, (None,))[0] == path]
        failed = failed or not data.get("passed")
        lines.append(f"  {' + '.join(held)}: {'PASS' if data.get('passed') else 'FAIL'}, finished {data.get('finished', '?')}, "
                     f"report {_relative(path.with_suffix('.txt'))}")
        for step in data.get("steps", []):
            lines.append(f"    [{'ok' if step['ok'] else 'FAIL'}] {step['name']}" + (f": {step['detail']}" if step.get("detail") else ""))
    if failed:
        return {"status": MISSING, "lines": lines}
    absent = [part for part in ("play", "soak") if part not in parts]
    if absent:
        lines.append("missing: " + ", ".join(f"`python -m k2c test {DEVICE_SUITES[part]}`" for part in absent))
        return {"status": PARTIAL, "lines": lines}
    if "extras" not in parts:
        lines.append("the optional extras were not checked on this device (`python -m k2c test device-extras`)")
    enough_soak = parts["soak"][1].get("soak", {}).get("seconds", 0) >= 30 * 60 - 5
    if device.get("emulator", True):
        lines.append("this run was on an emulator; the item asks for a physical device")
        return {"status": PARTIAL, "lines": lines}
    if not enough_soak:
        lines.append("the soak was shorter than 30 minutes")
        return {"status": PARTIAL, "lines": lines}
    return {"status": PROVEN, "lines": lines}


def item_multiplayer(suites: dict[str, dict]) -> dict:
    lines, parts = [], 0
    # The newest soak with two remote peers if there is one, else the newest soak.
    soaks = sorted((ROOT / "work" / "multiplayer").glob("soak*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    loaded = [(path, _load(path) or {}) for path in soaks]
    soak_path, soak = next(((path, data) for path, data in loaded if data.get("clients", 1) >= 2),
                           loaded[0] if loaded else (None, None))
    names = ("multiplayer", "multiplayer-soak", "multiplayer-soak3")
    ran = [suites[name] for name in names if name in suites]
    suite = ran[0] if len(ran) == len(names) and all(item["status"] == "PASS" for item in ran) else None
    if soak and suite:
        ok = soak.get("minutes", 0) >= 15 and soak.get("mismatches", 1) == 0 and soak.get("pairs_compared", 0) > 0
        roles = soak.get("roles") or {}
        who = "host + " + " + ".join(sorted(role for role in roles.values() if role != "host")) if roles else "host + client"
        lines.append(f"automated soak ({who}): {soak.get('minutes')} min, {soak.get('pairs_compared')} hash pairs, "
                     f"{soak.get('mismatches')} mismatches, {soak.get('distinct_hashes')} distinct hashes, days "
                     f"{soak.get('days', {}).get('start')} -> {soak.get('days', {}).get('host_end')}; {_relative(soak_path)}")
        for name, peer in (soak.get("peers") or {}).items():
            lines.append(f"  {name}: {peer.get('pairs_compared')} pairs, {peer.get('mismatches')} mismatches against the host")
        if "watcher" in roles.values():
            lines.append("the second remote participant watches: the game has two monarchs, so a third cannot act "
                         "(docs/decisions.md D7, docs/port/multiplayer.md \"Watching\")")
        for item in ran:
            lines.append(f"suite {item['name']}: {item['summary']}")
        clients = soak.get("clients", 1)
        if ok and clients >= 2:
            parts += 1
        elif ok:
            lines.append(f"the soak ran a host and {clients} client; the item asks for up to two others "
                         "(the game has two monarchs; see docs/decisions.md D7)")
    else:
        lines.append("missing: passing `python -m k2c test multiplayer multiplayer-soak multiplayer-soak3` runs "
                     "(the soaks last 15 minutes each)")
        for item in ran:
            if item["status"] != "PASS":
                lines.append(f"  [{item['status']}] {item['name']}: {item['summary']}")
    for path in sorted(REPORTS.glob("crossplay-*/report.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:1]:
        cross = _load(path) or {}
        lines.append(f"Android port with a PC instance ({_describe(cross.get('device', {}))}, relay on the PC): "
                     f"{cross.get('seconds', 0) / 60:.1f} min, {cross.get('pairs_compared')} hash pairs, "
                     f"{cross.get('mismatches')} mismatches, {'PASS' if cross.get('passed') else 'FAIL'}; {_relative(path)}")
    session = _load(REPORTS / "mobile-session" / "report.json")
    if session and session.get("passed") and session.get("network") == "cellular" and not session.get("device", {}).get("emulator", True):
        parts += 1
        lines.append(f"real device over mobile data: {_describe(session['device'])}, {session.get('minutes')} min through "
                     f"{session.get('relay')}, {session.get('pairs_compared')} hash pairs, {session.get('mismatches')} mismatches; "
                     f"{_relative(REPORTS / 'mobile-session' / 'report.json')}")
    else:
        lines.append("missing: one session of a physical device on mobile data through the deployed relay "
                     "(`python -m k2c mobilesession`)")
    status = PROVEN if parts == 2 else (PARTIAL if soak else MISSING)
    return {"status": status, "lines": lines}


def item_backend(suites: dict[str, dict]) -> dict:
    lines, passed = [], 0
    for name in ("backend", "backend-docker", "backend-proxy"):
        suite = suites.get(name)
        if suite:
            lines.append(f"suite {name}: {suite['status']}, {suite['summary']}")
            passed += suite["status"] == "PASS"
        else:
            lines.append(f"suite {name}: not in the recorded test run")
    deployed = _load(REPORTS / "relay-deployment" / "report.json")
    live = bool(deployed and deployed.get("ok") and deployed.get("public") and str(deployed.get("url", "")).startswith("wss://"))
    if live:
        lines.append(f"deployed relay: {deployed.get('url')} answered its health check through the proxy "
                     f"({_health_text(deployed.get('health'))}), and a host with two clients exchanged {deployed.get('frames_received')} "
                     f"frames after {deployed.get('idle_seconds')} s idle; {_relative(REPORTS / 'relay-deployment' / 'report.json')}")
    else:
        if deployed and deployed.get("ok"):
            lines.append(f"a relay check passed for {deployed.get('url')}, which is not a public wss:// address")
        lines.append("missing: the relay running behind a TLS reverse proxy such as Nginx Proxy Manager "
                     "(`python -m k2c relaycheck <wss://host>` records it)")
    if passed == 3 and live:
        return {"status": PROVEN, "lines": lines}
    return {"status": PARTIAL if passed else MISSING, "lines": lines}


def item_saves(suites: dict[str, dict]) -> dict:
    suite = suites.get("saves")
    if not suite:
        return {"status": MISSING, "lines": ["missing: `python -m k2c test saves`"]}
    lines = [f"suite saves: {suite['status']}, {suite['summary']}"]
    if suite["status"] != "PASS":
        return {"status": MISSING, "lines": lines}
    if "device" in suite["summary"] and "device skipped" not in suite["summary"]:
        return {"status": PROVEN, "lines": lines}
    lines.append("the round trip through the app on a device did not run (no device with the port connected)")
    return {"status": PARTIAL, "lines": lines}


def item_bench() -> dict:
    reports = _device_reports("bench")
    if not reports:
        return {"status": MISSING, "lines": ["missing: `python -m k2c test bench` on a device with the port and the official game"]}
    path, data = reports[0]
    device = data.get("device", {})
    lines = [f"{_describe(device)}, {data.get('seconds')} s of frames after {data.get('warmup')} s, "
             f"{data.get('cold_starts')} cold starts; {_relative(path)}", ""]
    lines.extend(data.get("table", "").splitlines())
    if not data.get("comparison", {}).get("passed"):
        return {"status": MISSING, "lines": lines}
    if device.get("emulator", True):
        lines.append("this comparison was made on an emulator; the item asks for the same physical device as the official game")
        return {"status": PARTIAL, "lines": lines}
    if data.get("like_for_like") is False:
        lines.append("the two games did not run the same kind of machine code (see the note above)")
        return {"status": PARTIAL, "lines": lines}
    return {"status": PROVEN, "lines": lines}


def _group(suites: dict[str, dict], title: str, names: tuple[str, ...], lines: list[str]) -> bool:
    """One group of suites of item 9: its lines, and whether every one of them passed."""
    lines.append(f"{title}:")
    passed = True
    for name in names:
        suite = suites.get(name)
        if suite is None:
            lines.append(f"  suite {name}: not in the recorded test run")
        else:
            lines.append(f"  suite {name}: {suite['status']}, {suite['summary']}")
        passed = passed and suite is not None and suite["status"] == "PASS"
    return passed


BROWSER_SUITES = ("web", "web-input", "web-saves")
CROSS_SUITES = ("device-coop", "web-coop", "web-android")
DIRECT_SUITES = ("rtc", "device-rtc", "nat", "multiplayer-nat", "multiplayer-soak-direct", "multiplayer-soak3-direct")


def _direct_frames(report: dict | None) -> int:
    """Frames a device received over the direct path in a recorded session, 0 when unknown."""
    direct = (report or {}).get("direct")
    device = direct.get("device") if isinstance(direct, dict) else None
    received = device.get("direct_data_received") if isinstance(device, dict) else None
    return received if isinstance(received, int) else 0


def _health_text(health) -> str:
    """The health answer in a few words: the relay's report keeps the whole JSON."""
    if isinstance(health, dict):
        return ", ".join(f"{key} {health[key]}" for key in ("status", "service", "version", "protocol", "open")
                         if key in health)
    return str(health)


def item_additions(suites: dict[str, dict]) -> dict:
    """Item 9: the browser version, cross-platform play and the direct path between players. Each
    part needs its suites passing in the recorded run; the direct path also needs one piece of
    evidence from outside the test PC. (The public relay is item 4.)"""
    lines: list[str] = []
    browser = _group(suites, "browser version (the build runs and plays in a desktop browser, input, saves)", BROWSER_SUITES, lines)
    cross = _group(suites, "cross-platform play (Android with the PC rig, browser with the rig, Android with browser)",
                   CROSS_SUITES, lines)
    direct = _group(suites, "peer to peer (the library, on Android, behind emulated NATs, the game through forced path switches)",
                    DIRECT_SUITES, lines)
    session = _load(REPORTS / "mobile-session" / "report.json")
    network = _load(REPORTS / "direct-network" / "report.json")
    real = next((data for data in (network, session)
                 if data and data.get("passed") and _direct_frames(data) > 0
                 and not data.get("device", {}).get("emulator", False)), None)
    if real:
        lines.append(f"  across two real networks: {_direct_frames(real)} frames received on the direct path, "
                     f"{real.get('pairs_compared')} hash pairs, {real.get('mismatches')} mismatches")
    else:
        lines.append("  missing: a session between two real networks in which the direct path carried the game "
                     "(every run so far was on this PC)")
    parts = [browser, cross, direct and bool(real)]
    if all(parts):
        return {"status": PROVEN, "lines": lines}
    known = any(name in suites for name in BROWSER_SUITES + CROSS_SUITES + DIRECT_SUITES)
    return {"status": PARTIAL if known else MISSING, "lines": lines}


def item_tests(run: dict | None) -> dict:
    if not run:
        return {"status": MISSING, "lines": ["missing: `python -m k2c test --strict`"]}
    commits = run.get("commits") or [run.get("commit")]
    lines = [f"`python -m k2c test{' --strict' if run.get('strict') else ''}` at commit {', '.join(str(c) for c in commits)}"
             f"{' (with uncommitted changes)' if run.get('uncommitted_changes') else ''}, "
             f"{'started ' + run['started'] + ', ' if run.get('started') else ''}finished {run.get('finished')}"]
    for suite in run.get("suites", []):
        when = f"{suite['started'][11:16]}  " if suite.get("started") else ""
        lines.append(f"  [{suite['status']:7s}] {suite['name']:17s} {suite['seconds']:7.1f}s  {when}{suite['summary']}")
    skipped = [suite["name"] for suite in run.get("suites", []) if suite["status"] == "SKIPPED"]
    failed = [suite["name"] for suite in run.get("suites", []) if suite["status"] == "FAIL"]
    if failed:
        lines.append("to repeat only what did not pass: `python -m k2c test --failed --strict`")
        return {"status": MISSING, "lines": lines}
    if skipped or not run.get("strict") or not run.get("all_suites", True):
        lines.append("not everything ran: " + (", ".join(skipped) + " skipped" if skipped else
                                               "some suites have no result yet" if not run.get("all_suites", True)
                                               else "the run was not strict"))
        return {"status": PARTIAL, "lines": lines}
    if len(commits) > 1 or run.get("uncommitted_changes"):
        # Suites repeated after a change do not show that the others still pass with it.
        lines.append("the suites did not all run at one clean commit; run the others again at the last one "
                     "(`python -m k2c test --strict`)")
        return {"status": PARTIAL, "lines": lines}
    return {"status": PROVEN, "lines": lines}


ITEMS = (
    (1, "One command builds a signed APK from the player's own game files on a clean checkout"),
    (2, "The APK runs on a physical device: 5 nights, save/load, 30-minute soak"),
    (3, "Online multiplayer with a join code: automated multi-client test, real-device session on mobile data"),
    (4, "Dockerized backend with a health check, behind a TLS reverse proxy such as Nginx Proxy Manager"),
    (5, "Save export and import, including PC saves; round-trip test"),
    (6, "Near-native performance against the unmodified official game on the same device"),
    (7, "Test tooling for unit, integration, multiplayer, saves and benchmarks; all passing from one command"),
    (9, "The additions: browser version, cross-platform multiplayer, peer to peer"),
    (8, "This report"),
)


def build() -> dict:
    run = _load(REPORTS / "test-run.json")
    suites = _suites(run)
    results = {1: item_build(), 2: item_device(), 3: item_multiplayer(suites), 4: item_backend(suites),
               5: item_saves(suites), 6: item_bench(), 7: item_tests(run), 9: item_additions(suites)}
    open_items = [number for number, result in results.items() if result["status"] != PROVEN]
    results[8] = {"status": PROVEN if not open_items else PARTIAL,
                  "lines": ["every item above is proven by the evidence listed" if not open_items else
                            "items not fully proven: " + ", ".join(str(number) for number in open_items)]}
    return {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "items": results,
            "complete": not open_items}


def render(report: dict) -> str:
    lines = ["VERIFICATION REPORT", f"generated {report['generated']} from the files in work/reports, work/multiplayer and dist", ""]
    for number, title in ITEMS:
        result = report["items"][number]
        lines.append(f"{number}. {title}")
        lines.append(f"   {result['status']}")
        lines.extend(f"   {line}" if line else "" for line in result["lines"])
        lines.append("")
    lines.append("OVERALL: " + ("every item is proven" if report["complete"] else "not complete"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c report", description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    report = build()
    text = render(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    (REPORTS).mkdir(parents=True, exist_ok=True)
    (REPORTS / "verification.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
