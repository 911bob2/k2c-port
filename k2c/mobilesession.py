# SPDX-License-Identifier: AGPL-3.0-or-later
"""A co-op session between the port on a device and the game on this PC, through a relay.

    python -m k2c mobilesession --relay wss://relay.example.org [--minutes 15]
    python -m k2c mobilesession --local-relay --minutes 5          # relay on this PC, reached over adb

The PC side is a headless desktop-rig instance; it hosts through the relay and gets a join code.
The port on the device joins with that code. For the given time both sides sample their game
state hash at the host's markers and the pairs are compared; relay round-trip times, the
device's network type and its process are recorded. The device's own saves are exported first
and put back afterwards.

To test a real device on mobile data, run it with the phone on mobile data
(Wi-Fi off; adb over USB keeps working) against the deployed relay. The report says which
network the device used and whether it is a physical device; ``python -m k2c report`` accepts
it only when both are right. The report is written to ``work/reports/mobile-session/`` (or
``work/reports/crossplay-<serial>/`` with ``--local-relay``).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from . import saves
from .androidsdk import ToolError
from .automation import AutomationError
from .device import PORT_PACKAGE, Device
from .devicetest import Game
from .relaycheck import normalize

REPORTS = Path(__file__).resolve().parents[1] / "work" / "reports"


def network_of(device: Device) -> dict:
    """The device's default network as Android's connectivity service reports it."""
    dump = device.shell("dumpsys connectivity", timeout=60)
    active = re.search(r"Active default network: (\d+)", dump)
    transport, detail = "unknown", ""
    if active:
        for line in dump.splitlines():
            if f"network{{{active.group(1)}}}" in line and "Transports:" in line:
                found = re.search(r"Transports: ([A-Z_|]+)", line)
                kind = re.search(r"ni\{(\w+)(?:\[([^\]]*)\])?", line)
                transport = (found.group(1) if found else "unknown").lower()
                detail = (kind.group(2) or kind.group(1)) if kind else ""
                break
    wifi_on = device.shell("settings get global wifi_on").strip()
    return {"transport": transport, "detail": detail, "wifi_enabled": wifi_on not in ("0", ""),
            "network": "cellular" if transport == "cellular" else ("wifi" if "wifi" in transport else transport)}


def _components(event: dict) -> dict:
    return dict(item.split("=", 1) for item in event.get("components", []))


def _path_summary(game) -> dict | None:
    """The direct path's state of one side (automation ``net_path``), or None for a build without it."""
    try:
        status = game.request("net_path", what="status")
    except AutomationError:
        return None
    links = status.get("links") or {}
    peers = links.get("peers") or []
    total = lambda key: sum(p.get(key, 0) for p in peers)
    return {"library": links.get("library"), "local_direct": bool(links.get("local_direct")),
            "send_path": [p.get("send_path") for p in peers], "selected_pair": [p.get("selected_pair") for p in peers],
            "switches_to_direct": total("switches_to_direct"), "switches_to_relay": total("switches_to_relay"),
            "attempts_started": total("attempts_started"), "offers_taken": total("offers_taken"),
            "direct_data_bytes": total("direct_data_bytes"), "direct_data_received": total("direct_data_received"),
            "relay_data_received": total("relay_data_received"), "last_error": [p.get("last_error") for p in peers]}


def run(device: Device, device_relay: str, host_relay: str, out_dir: Path, *, minutes: float = 15.0,
        time_scale: float = 4.0, interval: float = 5.0, package: str = PORT_PACKAGE, say=print) -> dict:
    from . import rig as rig_module
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if device.installed(package) is None:
        raise ToolError(f"{package} is not installed on {device.serial}")
    report: dict = {"device": device.describe(), "relay": device_relay, "host_relay": host_relay, "minutes": minutes,
                    "time_scale": time_scale, "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "passed": False}
    report["network_start"] = network_of(device)
    say(f"session: device network {report['network_start']['network']} ({report['network_start']['detail']}), "
        f"Wi-Fi {'on' if report['network_start']['wifi_enabled'] else 'off'}")

    game = Game(device, package)
    game.enable()
    kept = out_dir / ("saves-before" + saves.EXTENSION)
    kept.unlink(missing_ok=True)
    had_saves = True
    try:
        saves.export_from_device(device, kept, package)
    except saves.SaveError as error:
        if "no saves yet" not in str(error):
            game.disable()
            raise
        had_saves = False

    host_instance = host = phone = None
    try:
        say("session: starting the PC side (headless) and hosting through the relay")
        rig = rig_module.build_rig("macos")
        host_instance = rig_module.launch(rig, "mobile-session-host", automation=True,
                                          extra_env={"K2C_PLAYER_NAME": "PC"})
        host = host_instance.client(timeout=120)
        host.new_game()
        hosted = host.host(host_relay)
        report["net"] = hosted.get("net")
        say(f"session: the PC hosts (compatibility tag {hosted.get('net')}); the device joins with the code")

        game.kill()
        device.shell(f"pm clear {package}")
        game.enable()
        phone = game.start()
        joined = phone.join(device_relay, hosted["code"], wait=180)
        report["joined"] = {key: joined.get(key) for key in ("state", "net", "remote_name", "game_state")}
        say(f"session: the device plays in the PC's world (state {joined.get('state')})")

        host.rulers_invulnerable(True)
        host.timescale(time_scale)
        host.hash_stream(interval)
        started, pid_start = time.monotonic(), device.pid(package)
        deadline = started + minutes * 60
        rtts, networks, pids = [], [], {pid_start}
        while time.monotonic() < deadline:
            time.sleep(min(30.0, max(0.0, deadline - time.monotonic())))
            state = phone.net_state()
            rtts.append(state.get("relay_rtt_ms", -1))
            networks.append(network_of(device)["network"])
            pids.add(device.pid(package))
            if state.get("state") != "Connected":
                report["dropped"] = state
                break
        host.hash_stream(0)
        time.sleep(3)

        host_hashes = {e["seq"]: e for e in host.events_named("hash") if e.get("role") == "host"}
        phone_hashes = {e["seq"]: e for e in phone.events_named("hash") if e.get("role") == "client"}
        common = sorted(set(host_hashes) & set(phone_hashes))
        mismatches = []
        for seq in common:
            if host_hashes[seq]["hash"] != phone_hashes[seq]["hash"]:
                a, b = _components(host_hashes[seq]), _components(phone_hashes[seq])
                mismatches.append({"seq": seq, "differs": {name: [a.get(name), b.get(name)]
                                                           for name in sorted(set(a) | set(b)) if a.get(name) != b.get(name)}})
        host_state, phone_state = host.state(), phone.state()
        host_net, phone_net = host.net_state(), phone.net_state()
        report.update({
            "seconds": round(time.monotonic() - started, 1),
            "pairs_compared": len(common), "mismatches": len(mismatches), "mismatch_detail": mismatches[:10],
            "distinct_hashes": len({host_hashes[seq]["hash"] for seq in common}),
            "days": {"host": host_state.get("day"), "device": phone_state.get("day")},
            "exceptions": {"host": host_state.get("exceptions_logged"), "device": phone_state.get("exceptions_logged")},
            "relay_rtt_ms": {"device_samples": rtts, "device_max": max(rtts) if rtts else None,
                             "host_last": host_net.get("relay_rtt_ms")},
            "messages": {"host_sent": host_net.get("messages_sent"), "device_received": phone_net.get("messages_received"),
                         "device_dropped": phone_net.get("messages_dropped")},
            "networks_seen": sorted(set(networks)), "device_restarted": len(pids) > 1,
        })
        report["network_end"] = network_of(device)
        report["network"] = report["network_start"]["network"] if set(networks) <= {report["network_start"]["network"]} \
            else "changed"
        report["direct"] = direct = {"host": _path_summary(host), "device": _path_summary(phone)}
        expected_pairs = max(3, int(report["seconds"] / interval * 0.7))
        # Both sides able to go direct (library loaded, switch on): the game must have used it.
        direct["expected"] = bool(direct["host"] and direct["device"] and direct["host"]["local_direct"]
                                  and direct["device"]["local_direct"])
        direct_ok = not direct["expected"] or (direct["device"]["direct_data_received"] > 0
                                               and direct["host"]["direct_data_received"] > 0)
        report["passed"] = (len(common) >= expected_pairs and not mismatches and "dropped" not in report
                            and not report["device_restarted"] and report["exceptions"] == {"host": 0, "device": 0}
                            and direct_ok)
        try:
            device.screenshot(out_dir / "device.png")
        except ToolError:
            pass
        phone.leave()
    finally:
        for client in (phone, host):
            if client is not None:
                try:
                    client.quit()
                except (AutomationError, OSError):
                    pass
        if host is not None:
            host.close()
        if host_instance is not None:
            host_instance.wait(30)
            host_instance.kill()
        game.kill()
        if had_saves:
            saves.import_to_device(device, kept, package)
        else:
            device.shell(f"pm clear {package}")
        game.disable()
    report["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def run_local(device: Device, *, minutes: float = 5.0, time_scale: float = 4.0, say=print) -> dict:
    """A session through a relay started on this PC, which the device reaches over adb.

    ``adb reverse`` gives the device the PC's relay port on its own loopback, for an emulator
    and for a phone on USB alike, so no public relay is needed. This is the automated
    device-to-PC co-op test; it says nothing about mobile networks.
    """
    from .relaydev import LocalRelay
    with LocalRelay.start() as relay:
        device.adb("reverse", f"tcp:{relay.port}", f"tcp:{relay.port}")
        try:
            return run(device, relay.url, relay.url, REPORTS / f"crossplay-{device.serial}", minutes=minutes,
                       time_scale=time_scale, say=say)
        finally:
            device.adb("reverse", "--remove", f"tcp:{relay.port}", check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c mobilesession", description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--relay", help="the deployed relay's public address, e.g. wss://relay.example.org")
    where.add_argument("--local-relay", action="store_true",
                       help="start a relay on this PC and let the device reach it over adb (no public relay needed)")
    parser.add_argument("--minutes", type=float, default=15.0)
    parser.add_argument("--time-scale", type=float, default=4.0, help="game speed on the host during the session")
    args = parser.parse_args(argv)
    try:
        from . import devicelock
        device = Device.pick()
        with devicelock.one_run_at_a_time(device.serial, "a multiplayer session (k2c mobilesession)"):
            if args.local_relay:
                report = run_local(device, minutes=args.minutes, time_scale=args.time_scale)
            else:
                url, _ = normalize(args.relay)
                report = run(device, url, url, REPORTS / "mobile-session", minutes=args.minutes,
                             time_scale=args.time_scale)
    except (ToolError, AutomationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"session: {report['device'].get('model')} on {report['network']} through {report['relay']}: "
          f"{report['seconds'] / 60:.1f} min, {report['pairs_compared']} hash pairs, {report['mismatches']} mismatches, "
          f"device relay RTT up to {report['relay_rtt_ms']['device_max']} ms, days {report['days']}: "
          + ("PASS" if report["passed"] else "FAIL"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
