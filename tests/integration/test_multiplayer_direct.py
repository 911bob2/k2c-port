# SPDX-License-Identifier: AGPL-3.0-or-later
"""The direct path inside online co-op on the desktop rig (docs/port/multiplayer.md, "Direct path").

Every instance except ``DirectAddresses``' runs with ``K2C_DIRECT_LOOPBACK=1``: the direct
connection binds 127.0.0.1 and may use loopback candidates, and no STUN server is used, so nothing
leaves this machine.

``DirectSwitching``  host + client through a local relay: the direct path comes up, then a seeded
                     schedule closes it, swallows it one way or both ways on either side, and brings
                     it back, again and again, while paired state hashes are compared. Then a
                     watcher joins while the host closes every direct path under a world-sync burst;
                     the relay's fullest send queue is read from its metrics. ``K2C_DIRECT_SECONDS``
                     (default 150) is the length of the schedule.
``DirectCompat``     one side behaves like a build without the link layer (``K2C_NET_LINKS=0``), in
                     both directions: the game runs on plain relay frames exactly as before.
``DirectAddresses``  what a side offers: two instances on every interface of this machine (no
                     loopback knob, no STUN) go direct and offer no withheld address (a VPN's,
                     link-local); two with ``K2C_DIRECT_SRFLX_ONLY=1`` and a STUN responder on
                     127.0.0.1 go direct on server-reflexive candidates alone.
``DirectSoak``       the switching schedule for ``K2C_MP_MINUTES`` minutes (default 15) at normal
                     game speed: host + client, or with ``K2C_DIRECT_WATCHER=1`` host + client +
                     watcher. Suites ``multiplayer-soak-direct`` and ``multiplayer-soak3-direct``.

Reports land in ``work/multiplayer/direct-*.json``. Runs only through ``python -m k2c test``.
"""
from __future__ import annotations

import ipaddress
import json
import os
import random
import socket
import struct
import threading
import time
import unittest
import urllib.request
import zlib
from pathlib import Path

from tests.integration import mp_support as mp

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "work" / "multiplayer"
LOOPBACK = {"K2C_DIRECT_LOOPBACK": "1", "K2C_STUN": "none"}
#: Every fault the schedule applies: (name, side whose path is touched, net_path action, dir).
FAULTS = [
    ("close_host", "host", "close", ""),
    ("close_joiner", "joiner", "close", ""),
    ("swallow_out_host", "host", "blackhole", "out"),
    ("swallow_out_joiner", "joiner", "blackhole", "out"),
    ("swallow_in_host", "host", "blackhole", "in"),
    ("swallow_both_host", "host", "blackhole", "both"),
    ("swallow_both_joiner", "joiner", "blackhole", "both"),
]
#: Counters summed over a side's peers for the report.
SUMS = ("switches_to_direct", "switches_to_relay", "direct_attached", "direct_deaths", "attempts_started",
        "relay_wire_bytes", "direct_wire_bytes", "direct_data_bytes", "direct_data_frames", "direct_data_received",
        "relay_data_received", "retransmitted_frames", "retransmitted_bytes", "duplicates_received",
        "frames_sent", "frames_delivered", "swallowed_in", "swallowed_out")
MAXES = ("max_retained_bytes", "max_reorder_bytes", "max_output_bytes", "max_relay_inflight_bytes",
         "max_direct_inflight_bytes")


class _Pool:
    """Named instances with their own environment; always cleaned up (quit, then kill)."""

    def __init__(self):
        self.instances = {}
        self.games = {}

    def start(self, name: str, player: str, env: dict[str, str] | None = None):
        instance = mp.launch(name, player, env)
        self.instances[name] = instance
        self.games[name] = instance.client(timeout=150)
        return self.games[name]

    def close(self):
        for game in self.games.values():
            try:
                game.quit()
            except Exception:
                pass
        for instance in self.instances.values():
            instance.wait(30)
        for game in self.games.values():
            game.close()
        for instance in self.instances.values():
            instance.kill()


def path_state(game) -> dict:
    return game.request("net_path", what="status")


def peer_of(status: dict, peer: int) -> dict | None:
    for entry in (status.get("links") or {}).get("peers", []):
        if entry["peer"] == peer:
            return entry
    return None


def sends(game, peer: int) -> str | None:
    entry = peer_of(path_state(game), peer)
    return None if entry is None else entry["send_path"]


def relay_gauges(relay) -> dict[str, float]:
    with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/metrics", timeout=10) as reply:
        text = reply.read().decode("utf-8", "replace")
    gauges = {}
    for line in text.splitlines():
        if line.startswith("k2c_relay_send_queue_max_"):
            name, _, value = line.partition(" ")
            gauges[name] = float(value)
    return gauges


def summarize(status: dict) -> dict:
    peers = (status.get("links") or {}).get("peers", [])
    out = {key: sum(p.get(key, 0) for p in peers) for key in SUMS}
    out.update({key: max([p.get(key, 0) for p in peers] or [0]) for key in MAXES})
    out["ended"] = [p["peer"] for p in peers if p.get("ended")]
    out["end_reasons"] = [p.get("end_reason") for p in peers if p.get("ended")]
    out["burst_closed_at_unacked"] = [p.get("burst_closed_at_unacked", 0) for p in peers]
    return out


class Schedule:
    """The seeded fault schedule over one host-joiner pair (and, with a watcher, its pair too)."""

    def __init__(self, seed: int, host, joiners: dict[int, object], quick: bool):
        self.rng = random.Random(seed)
        self.seed = seed
        self.host = host
        self.joiners = joiners          # host's peer number -> the joiner's game
        self.quick = quick
        self.cycles = []
        self.counts = {name: 0 for name, *_ in FAULTS}
        self.retries_by = {"host": 0, "joiner": 0}
        self.not_up = 0
        self.joiner_retry_at = {}

    def _both(self, peer: int, path: str) -> bool:
        return sends(self.host, peer) == path and sends(self.joiners[peer], 0) == path

    def wait_direct(self, peer: int, timeout: float = 60.0) -> float:
        start = time.monotonic()
        try:
            mp.wait_until(lambda: self._both(peer, "direct"), timeout, interval=0.5, what=f"direct path to peer {peer}")
        except AssertionError:
            # Once more on a fresh attempt: a loaded machine can miss the open timeout.
            self.not_up += 1
            self.host.request("net_path", what="retry", peer=peer)
            mp.wait_until(lambda: self._both(peer, "direct"), timeout, interval=0.5, what=f"direct path to peer {peer} (retried)")
        return time.monotonic() - start

    def cycle(self, deadline: float) -> None:
        rng = self.rng
        peer = rng.choice(sorted(self.joiners))
        joiner = self.joiners[peer]
        up_s = self.wait_direct(peer)
        hold = rng.uniform(3, 10) if self.quick else rng.uniform(5, 30)
        time.sleep(max(0.0, min(hold, deadline - time.monotonic())))
        name, side, action, direction = rng.choice(FAULTS)
        game, target = (self.host, peer) if side == "host" else (joiner, 0)
        game.request("net_path", what=action, peer=target, dir=direction)
        self.counts[name] += 1
        t0 = time.monotonic()
        mp.wait_until(lambda: self._both(peer, "relay"), 60, interval=0.25, what=f"relay after {name}")
        to_relay_s = time.monotonic() - t0
        relay_hold = rng.uniform(2, 8) if self.quick else rng.uniform(3, 20)
        time.sleep(max(0.0, min(relay_hold, deadline - time.monotonic())))
        if action == "blackhole":
            game.request("net_path", what="restore", peer=target, dir="both", check=False)
        # Brought back: by the host at once, or by the joiner asking the host for a new attempt. The
        # host heeds "retry please" once per 30 s (a hostile-peer limit), so a joiner asks only then.
        by = rng.choice(("host", "joiner"))
        now = time.monotonic()
        if by == "joiner" and now - self.joiner_retry_at.get(peer, -1e9) < 35:
            by = "host"
        if by == "joiner":
            self.joiner_retry_at[peer] = now
        if by == "host":
            self.host.request("net_path", what="retry", peer=peer)
        else:
            joiner.request("net_path", what="retry", peer=0)
        self.retries_by[by] += 1
        self.cycles.append({"peer": peer, "fault": name, "direct_after_s": round(up_s, 1), "held_s": round(hold, 1),
                            "relay_after_s": round(to_relay_s, 1), "relay_held_s": round(relay_hold, 1), "back_by": by})

    def run(self, seconds: float, on_poll=None) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.cycle(deadline)
            if on_poll:
                on_poll()
        # It ends on the direct path, so the counters show the last return.
        for peer in self.joiners:
            self.wait_direct(peer)


def hash_report(host_events, others: dict[str, tuple[list, str]]) -> dict:
    out = {}
    for name, (events, role) in others.items():
        pairs = mp.pair_samples(host_events, events, role=role)
        mismatches = [{"seq": h["seq"], "host": h["hash"], name: c["hash"], "components": mp.differing(h, c)}
                      for h, c in pairs if h["hash"] != c["hash"]]
        out[name] = {"pairs": len(pairs), "mismatches": len(mismatches), "detail": mismatches[:10],
                     "distinct": len({h["hash"] for h, _ in pairs})}
    return out


def write_report(kind: str, report: dict) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / time.strftime(f"direct-{kind}-%Y%m%d-%H%M%S.json")
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path


class _DirectRun:
    """Shared run of a switching schedule; subclasses say how long and with whom."""
    SECONDS = 150.0
    WATCHER_IN_SCHEDULE = False     # the watcher is part of the schedule from the start
    BURST_WATCHER = False           # a watcher joins under a world-sync burst after the schedule
    QUICK = True
    KIND = "switching"
    SEED = int(os.environ.get("K2C_DIRECT_SEED", "20261206") or 20261206)
    INTERVAL = 1.0
    POLL = 10.0

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="direct-" + cls.KIND, env={"K2C_RELAY_METRICS": "1"})
        cls.pool = _Pool()
        cls.error = None
        cls.polls = []
        cls.results = {}
        try:
            cls._run()
        except Exception as error:
            cls.error = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            try:
                cls._report()
            finally:
                cls.pool.close()
                cls.relay.stop()

    @classmethod
    def _run(cls):
        r = cls.results
        url = cls.relay.url
        H = cls.pool.start("dp-host", "Hosty", LOOPBACK)
        C = cls.pool.start("dp-client", "Clienty", LOOPBACK)
        W = cls.pool.start("dp-watcher", "Watchy", LOOPBACK) if cls.WATCHER_IN_SCHEDULE or cls.BURST_WATCHER else None
        for game in (H, C, W):
            if game is not None:
                game.new_game()
        code = H.host(url)["code"]
        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        cls.invulnerable = H.rulers_invulnerable(True)
        joiners = {}
        # The host numbers its peers as the relay does: the player's is the one link it has now.
        for entry in path_state(H)["links"]["peers"]:
            joiners[entry["peer"]] = C
        if cls.WATCHER_IN_SCHEDULE:
            mp.watch(W, url, code)
            mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher in the world")
            for entry in path_state(H)["links"]["peers"]:
                if entry["peer"] not in joiners:
                    joiners[entry["peer"]] = W
        r["peers"] = sorted(joiners)
        H.hash_stream(cls.INTERVAL)
        r["start_day"] = H.state()["day"]
        schedule = Schedule(cls.SEED, H, joiners, cls.QUICK)
        cls.schedule = schedule
        begin = time.monotonic()
        step = [0]
        others = [("client", C)] + ([("watcher", W)] if cls.WATCHER_IN_SCHEDULE else [])

        def poll():
            # The player walks back and forth and pays now and then: traffic both ways.
            step[0] += 1
            C.request("input", move=(1 if step[0] % 4 in (1, 2) else -1), gallop=step[0] % 3 == 0, pay=step[0] % 2 == 0,
                      seconds=4)
            for name, instance in cls.pool.instances.items():
                if not instance.running():
                    raise AssertionError(f"{name} exited")
            nets = {"host": H.net_state(), **{name: game.net_state() for name, game in others}}
            cls.polls.append({"t": round(time.monotonic() - begin, 1),
                              **{name: {k: n.get(k) for k in ("state", "heartbeat_age", "messages_dropped")} for name, n in nets.items()}})
            if any(n["state"] != "Connected" for n in nets.values()):
                raise AssertionError("session dropped: " + ", ".join(f"{k} {n['state']}/{n['last_error']}" for k, n in nets.items()))

        schedule.run(cls.SECONDS, poll)
        r["schedule_s"] = round(time.monotonic() - begin, 1)
        C.request("input", move=0, seconds=0)
        if cls.BURST_WATCHER:
            # Every direct path the host has or opens is closed once 16 KiB wait unacknowledged on
            # it: the watcher's world sync starts on the direct path and finishes on the relay.
            r["burst_set"] = H.request("net_path", what="close_on_burst", peer=-1, value=16384)
            r["gauges_before"] = relay_gauges(cls.relay)
            mp.watch(W, url, code)
            mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher in the world")
            r["gauges_after"] = relay_gauges(cls.relay)
            others.append(("watcher", W))
            time.sleep(25)
        H.hash_stream(0)
        time.sleep(2 * cls.INTERVAL + 2)
        r["host_path"] = path_state(H)
        r["paths"] = {name: path_state(game) for name, game in others}
        r["nets"] = {"host": H.net_state(), **{name: game.net_state() for name, game in others}}
        r["games"] = {"host": H.state(), **{name: game.state() for name, game in others}}
        r["others"] = [name for name, _ in others]

    @classmethod
    def _report(cls):
        names = {"host": "dp-host", "client": "dp-client", "watcher": "dp-watcher"}
        host_events = cls.events.get(names["host"], [])
        others = {name: (cls.events.get(names[name], []), "watcher" if name == "watcher" else "client")
                  for name in cls.results.get("others", ["client"])}
        schedule = getattr(cls, "schedule", None)
        r = cls.results
        cls.report = {
            "kind": cls.KIND, "seed": cls.SEED, "error": cls.error, "schedule_s": r.get("schedule_s"),
            "hashes": hash_report(host_events, others),
            "cycles": len(schedule.cycles) if schedule else 0,
            "faults": schedule.counts if schedule else {}, "back_by": schedule.retries_by if schedule else {},
            "not_up_first_time": schedule.not_up if schedule else 0,
            "host_links": summarize(r["host_path"]) if "host_path" in r else None,
            "joiner_links": {name: summarize(status) for name, status in r.get("paths", {}).items()},
            "messages_dropped": {name: n.get("messages_dropped") for name, n in r.get("nets", {}).items()},
            "exceptions": {name: len(mp.exceptions(events)) for name, events in cls.events.items()},
            "relay_gauges": {"before_burst": r.get("gauges_before"), "after_burst": r.get("gauges_after")},
            "days": {"start": r.get("start_day"), "end": (r.get("games", {}).get("host") or {}).get("day")},
            "cycle_detail": schedule.cycles if schedule else [],
            "polls": cls.polls,
        }
        cls.report_path = write_report(cls.KIND, cls.report)
        hashes = cls.report["hashes"]
        host = cls.report["host_links"] or {}
        print(f"\nSOAK_DIRECT_{cls.KIND.upper()}: {cls.report['schedule_s']} s, "
              + ", ".join(f"{n} {h['pairs']} pairs/{h['mismatches']} mismatches" for n, h in hashes.items())
              + f", {cls.report['cycles']} cycles {cls.report['faults']}, host switches "
              f"{host.get('switches_to_direct')}/{host.get('switches_to_relay')}, host direct data "
              f"{host.get('direct_data_bytes')} B, relay wire {host.get('relay_wire_bytes')} B, report {cls.report_path}",
              flush=True)

    # ---- checks ---------------------------------------------------------------------------------

    def test_ran_to_the_end(self):
        self.assertIsNone(self.error, self.error)

    def test_every_hash_pair_matches(self):
        for name, h in self.report["hashes"].items():
            self.assertEqual(h["mismatches"], 0, f"{name}: {h['detail'][:3]}")
            self.assertGreaterEqual(h["pairs"], 10, name)

    def test_no_exception_and_nothing_dropped(self):
        self.assertEqual(self.report["exceptions"], {name: 0 for name in self.report["exceptions"]})
        self.assertTrue(self.report["messages_dropped"])
        for name, dropped in self.report["messages_dropped"].items():
            self.assertEqual(dropped, 0, name)
        host = self.report["host_links"]
        self.assertIsNotNone(host)
        self.assertEqual(host["ended"], [], host["end_reasons"])
        for name, links in self.report["joiner_links"].items():
            self.assertEqual(links["ended"], [], f"{name}: {links['end_reasons']}")

    def test_paths_switched_and_carried_the_game(self):
        host = self.report["host_links"]
        cycles = self.report["cycles"]
        self.assertGreaterEqual(cycles, 3)
        # Every cycle is one switch away from direct and one back (plus the first opening).
        self.assertGreaterEqual(host["switches_to_relay"], cycles)
        self.assertGreaterEqual(host["switches_to_direct"], cycles + 1)
        self.assertGreater(host["direct_data_bytes"], 0)
        self.assertGreater(host["direct_data_received"], 0)
        swallows = sum(n for name, n in self.report["faults"].items() if name.startswith("swallow"))
        if swallows:
            swallowed = host["swallowed_in"] + host["swallowed_out"] + sum(
                links["swallowed_in"] + links["swallowed_out"] for links in self.report["joiner_links"].values())
            self.assertGreater(swallowed, 0, "swallowing faults were applied but nothing was swallowed")
        for name, links in self.report["joiner_links"].items():
            self.assertGreater(links["direct_data_received"], 0, name)
            if name == "client" or self.WATCHER_IN_SCHEDULE:
                self.assertGreater(links["direct_data_bytes"], 0, name)
                self.assertGreaterEqual(links["switches_to_relay"], 1, name)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class DirectSwitching(_DirectRun, unittest.TestCase):
    SECONDS = float(os.environ.get("K2C_DIRECT_SECONDS", "150") or 150)
    BURST_WATCHER = True
    KIND = "switching"

    def test_watcher_joined_under_a_burst_without_filling_the_relay(self):
        r = self.results
        self.assertIn("gauges_after", r, self.error)
        host = summarize(r["host_path"])
        # The watcher's world sync began on the direct path and the path was closed under it.
        self.assertTrue(any(v > 0 for v in host["burst_closed_at_unacked"]), host["burst_closed_at_unacked"])
        gauges = r["gauges_after"]
        queue_limit = 1 << 20   # K2C_RELAY_SEND_QUEUE_BYTES default
        self.assertLess(gauges.get("k2c_relay_send_queue_max_bytes", 0), queue_limit, gauges)
        self.assertEqual(r["nets"]["watcher"]["state"], "Connected")


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class DirectCompat(unittest.TestCase):
    """A side with the link layer and a side without (K2C_NET_LINKS=0), each hosting once."""

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="direct-compat")
        cls.pool = _Pool()
        cls.results = {}
        cls.error = None
        try:
            cls._run()
        except Exception as error:
            cls.error = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _one(cls, key: str, host, client, seconds: float = 20.0):
        url = cls.relay.url
        code = host.host(url)["code"]
        client.join(url, code)
        mp.wait_until(lambda: host.net_state()["state"] == "Connected", 60, what="host Connected")
        seq_from = len(host.events)
        host.hash_stream(0.5)
        time.sleep(seconds)
        host.hash_stream(0)
        time.sleep(2)
        cls.results[key] = {"host_path": path_state(host), "client_path": path_state(client),
                            "host_net": host.net_state(), "client_net": client.net_state(),
                            "pairs": [(h["hash"], c["hash"]) for h, c in mp.pair_samples(host.events[seq_from:], client.events)]}
        client.leave()
        mp.wait_until(lambda: host.net_state()["peers"] == 0, 60, what="host without its player")
        host.leave()
        mp.wait_until(lambda: host.net_state()["state"] in ("Idle", "Failed"), 60, what="host idle")
        mp.wait_until(lambda: client.net_state()["state"] in ("Idle", "Failed"), 60, what="client idle")

    @classmethod
    def _run(cls):
        new = cls.pool.start("dp-new", "Newer", LOOPBACK)
        old = cls.pool.start("dp-old", "Older", {**LOOPBACK, "K2C_NET_LINKS": "0"})
        for game in (new, old):
            game.new_game()
            game.save()
        cls._one("new_hosts", new, old)
        # The client that lost its host went back to its title screen or its own campaign; to host,
        # it continues its saved campaign.
        state = mp.wait_until(lambda: (lambda s: s if s["program_state"] in ("ShowingSplash", "RunningGame") else None)(
            old.state()), 180, what="the older side back in its own game")
        if not (state["program_state"] == "RunningGame" and state["game_state"] == "Playing"):
            old.request("continue_game", timeout=300)
        cls._one("old_hosts", old, new)

    def _case(self, key):
        self.assertIsNone(self.error, self.error)
        return self.results[key]

    def _check(self, key, new_side, old_side):
        case = self._case(key)
        pairs = case["pairs"]
        self.assertGreaterEqual(len(pairs), 10)
        self.assertEqual([p for p in pairs if p[0] != p[1]], [])
        new_peer = case[new_side + "_path"]["links"]["peers"][0]
        old_links = case[old_side + "_path"]["links"]
        # The side with links announced itself and then stayed plain: nothing numbered, no direct.
        self.assertFalse(old_links["announce"])
        self.assertFalse(new_peer["caps_received"])
        self.assertFalse(new_peer["numbering"])
        self.assertEqual(new_peer["direct_frames"], 0)
        self.assertEqual(new_peer["attempts_started"], 0)
        self.assertGreater(new_peer["plain_sent"], 0)
        old_peer = old_links["peers"][0]
        self.assertFalse(old_peer["caps_sent"])
        self.assertEqual(old_peer["relay_frames"] - old_peer["plain_sent"], 0, "the older side sent only plain frames")
        for side in ("host", "client"):
            self.assertEqual(case[side + "_net"]["messages_dropped"], 0, side)

    def test_new_host_old_client(self):
        self._check("new_hosts", "host", "client")

    def test_old_host_new_client(self):
        self._check("old_hosts", "client", "host")

    def test_no_exceptions(self):
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")


class _StunResponder:
    """Just enough STUN (RFC 8489) on 127.0.0.1: a Binding request is answered with the sender's
    address (XOR-MAPPED-ADDRESS) and a FINGERPRINT, so the library gets a loopback
    server-reflexive candidate."""
    COOKIE = 0x2112A442

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.answered = 0
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="test STUN", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop:
            try:
                data, (host, port) = self.sock.recvfrom(2048)
            except OSError:
                continue
            if len(data) < 20 or data[:2] != b"\x00\x01" or struct.unpack(">I", data[4:8])[0] != self.COOKIE:
                continue
            address = bytes(a ^ c for a, c in zip(socket.inet_aton(host), data[4:8]))
            mapped = struct.pack(">HHBBH", 0x0020, 8, 0, 1, port ^ (self.COOKIE >> 16)) + address
            head = struct.pack(">HH", 0x0101, len(mapped) + 8) + data[4:20]
            crc = (zlib.crc32(head + mapped) ^ 0x5354554E) & 0xFFFFFFFF
            try:
                self.sock.sendto(head + mapped + struct.pack(">HHI", 0x8028, 4, crc), (host, port))
                self.answered += 1
            except OSError:
                pass

    def stop(self):
        self._stop = True
        self._thread.join(2)
        self.sock.close()


def never_offered(address: str) -> bool:
    """The ranges a description must never name (OwnCandidates), checked here on its own."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return not address.endswith(".local")
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.version == 4:
        return ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10")
    return ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("fc00::/7")


def pair_kinds(selected_pair: str) -> str:
    """"local/remote" as kinds and types (loopback host, private srflx, ...): no address in a log."""
    out = []
    for part in selected_pair.split("|"):
        fields = part.split(" ")
        if len(fields) < 8:
            out.append("?")
            continue
        try:
            ip = ipaddress.ip_address(fields[4].split("%")[0])
            kind = "loopback" if ip.is_loopback else "private" if ip.is_private else "public"
        except ValueError:
            kind = "name"
        out.append(f"IPv{ip.version if kind != 'name' else '?'} {kind} {fields[7]}")
    return "/".join(out)


def local_kinds() -> set[str]:
    """Which withheld kinds this machine has an address of ("shared", "unique_local")."""
    kinds = set()
    for info in socket.getaddrinfo(socket.gethostname(), None):
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            continue
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            kinds.add("shared")
        if ip.version == 6 and ip in ipaddress.ip_network("fc00::/7"):
            kinds.add("unique_local")
    return kinds


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class DirectAddresses(unittest.TestCase):
    """What a side offers (docs/port/multiplayer.md, "Direct path", "What a side offers"): two instances
    on every interface of this machine (no loopback knob, no STUN) still go direct, and neither
    offered an address of a withheld range (a VPN's, a link-local one); then two instances with
    ``K2C_DIRECT_SRFLX_ONLY=1`` and a STUN server on 127.0.0.1 go direct offering nothing but
    server-reflexive candidates (the NAT emulator's setup). The counters come from ``net_path``."""

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="direct-addresses")
        cls.results = {}
        cls.errors = {}
        cls.kinds = local_kinds()
        cls.stun = _StunResponder()
        try:
            cls._session("interfaces", {"K2C_STUN": "none"})
            cls._session("srflx_only", {"K2C_DIRECT_LOOPBACK": "1", "K2C_STUN": f"stun:127.0.0.1:{cls.stun.port}",
                                        "K2C_DIRECT_SRFLX_ONLY": "1"})
        finally:
            cls.stun.stop()
            cls.relay.stop()
        for key, r in cls.results.items():
            sides = ", ".join(f"{side} offered {p['candidates_offered']} withheld {p['candidates_withheld']} ({p['withheld_why']})"
                              for side, p in (("host", r["host"]), ("client", r["client"])))
            print(f"\nDIRECT_ADDRESSES {key}: {sides}, open {r['host']['open_ms']} ms, "
                  f"host's pair ends {pair_kinds(r['host']['selected_pair'])}", flush=True)

    @classmethod
    def _session(cls, key: str, env: dict[str, str]):
        pool = _Pool()
        try:
            H = pool.start(f"da-{key}-host", "Hosty", env)
            C = pool.start(f"da-{key}-client", "Clienty", env)
            for game in (H, C):
                game.new_game()
            url = cls.relay.url
            code = H.host(url)["code"]
            C.join(url, code)
            mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
            peer = path_state(H)["links"]["peers"][0]["peer"]

            def both_direct():
                return sends(H, peer) == "direct" and sends(C, 0) == "direct"

            try:
                mp.wait_until(both_direct, 60, interval=0.5, what="direct path")
            except AssertionError:
                H.request("net_path", what="retry", peer=peer)   # once more: a loaded machine
                mp.wait_until(both_direct, 60, interval=0.5, what="direct path (retried)")
            C.request("input", move=1, seconds=3)
            time.sleep(5)
            host, client = path_state(H), path_state(C)
            cls.results[key] = {"host": peer_of(host, peer), "client": peer_of(client, 0),
                                "host_links": host["links"], "client_links": client["links"]}
        except Exception as error:
            cls.errors[key] = f"{type(error).__name__}: {error}"
        finally:
            pool.close()

    def _result(self, key):
        self.assertNotIn(key, self.errors, self.errors.get(key))
        return self.results[key]

    def test_every_interface_goes_direct_without_withheld_addresses(self):
        r = self._result("interfaces")
        self.assertEqual(r["host_links"]["bind"], "")
        for side in ("host", "client"):
            p = r[side]
            self.assertEqual(p["send_path"], "direct", side)
            self.assertGreater(p["direct_data_received"], 0, side)
            self.assertGreaterEqual(p["candidates_offered"], 1, side)
            offered = [entry.split(" ")[0] for entry in p["offered_candidates"].split(",") if entry]
            self.assertEqual(len(offered), p["candidates_offered"], side)
            self.assertEqual([a for a in offered if never_offered(a)], [], f"{side} offered a withheld range")
            for kind in self.kinds:
                self.assertIn(kind + ":", p["withheld_why"], f"{side}: this machine has a {kind} address")
            # The pair in use ("local|remote"): the remote end is one the other side offered.
            parts = p["selected_pair"].split("|")
            self.assertEqual(len(parts), 2, f"{side}: selected pair")
            remote = parts[1].split(" ")
            self.assertFalse(len(remote) > 7 and remote[7] == "host" and never_offered(remote[4]),
                             f"{side}: the selected pair's remote end is a withheld address")

    def test_server_reflexive_only_goes_direct_with_no_host_candidate(self):
        r = self._result("srflx_only")
        self.assertGreaterEqual(self.stun.answered, 2)
        for side in ("host", "client"):
            p = r[side]
            self.assertEqual(p["send_path"], "direct", side)
            self.assertFalse(r[side + "_links"]["offer_host"], side)
            self.assertEqual(p["withheld_why"], "host_off:1", side)
            entries = [entry for entry in p["offered_candidates"].split(",") if entry]
            self.assertTrue(entries, side)
            self.assertTrue(all(entry.endswith(" srflx") for entry in entries), f"{side}: {entries}")


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
@unittest.skipUnless(os.environ.get("K2C_DIRECT_SOAK") == "1", "the direct-path soak has its own suite: "
                     "`python -m k2c test multiplayer-soak-direct multiplayer-soak3-direct`")
class DirectSoak(_DirectRun, unittest.TestCase):
    SECONDS = float(os.environ.get("K2C_MP_MINUTES", "15") or 15) * 60
    WATCHER_IN_SCHEDULE = os.environ.get("K2C_DIRECT_WATCHER") == "1"
    QUICK = False
    KIND = "soak3" if os.environ.get("K2C_DIRECT_WATCHER") == "1" else "soak"
    INTERVAL = 2.0

    def test_long_enough(self):
        self.assertGreaterEqual(self.report["schedule_s"] or 0, self.SECONDS)
        for name, h in self.report["hashes"].items():
            self.assertGreaterEqual(h["pairs"], int(self.SECONDS / self.INTERVAL * 0.5), name)
            self.assertGreater(h["distinct"], 3, name)


if __name__ == "__main__":
    unittest.main()
