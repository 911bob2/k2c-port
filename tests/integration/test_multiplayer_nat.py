# SPDX-License-Identifier: AGPL-3.0-or-later
"""The game's direct path behind emulated NATs (experiment E5, phase 2: docs/research/direct-path-experiments.md 6).

Three desktop rig instances (host, client, watcher) through a local relay; each binds its own
loopback address behind its own NAT of the user-space emulator (k2c/natlab.py), which is also its
only STUN server, and offers server-reflexive candidates only (``K2C_DIRECT_BIND``,
``K2C_DIRECT_SRFLX_ONLY``, ``K2C_DIRECT_LOOPBACK``, ``K2C_STUN``). The relay is reached directly,
not through the emulator: only the direct path sees NATs and faults. Paired state hashes are
compared throughout, at normal game speed. One session, in this order:

1. host and client symmetric: no direct path can open; the game stays on the relay while the host
   makes its attempts (what ``net_path`` and the panel's label say, how many attempts);
2. both made port-restricted at run time (their NATs "restart"), the host retries: the direct path
   opens on server-reflexive candidates and carries the game;
3. a silent blackhole on the open direct path, both directions, then host>client only: the time
   until each side is back on the relay, then the time until the direct path returns by itself
   after the fault is lifted;
4. 2 % loss and 80 ms +- 20 ms delay on every path: which path carries the game, the link's RTT,
   retransmissions; then the watcher (port-restricted, the third NAT) joins under the fault, so
   its world sync runs through it.

Suite ``multiplayer-nat``; skipped unless ``K2C_MP_NAT=1`` (the suite sets it) and when the
library, the game copy, the Unity editor or Go is missing. Report: work/multiplayer/nat-*.json.
"""
from __future__ import annotations

import json
import os
import statistics
import time
import unittest
from pathlib import Path

from tests.integration import mp_support as mp
from tests.integration.test_multiplayer_direct import _Pool, hash_report, pair_kinds, path_state, peer_of, relay_gauges

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "work" / "multiplayer"
RUN_NAT = os.environ.get("K2C_MP_NAT") == "1"
BLOCK = 41
SYMMETRIC_S = float(os.environ.get("K2C_NAT_SYMMETRIC_S", "100") or 100)
LOSSY_S = float(os.environ.get("K2C_NAT_LOSSY_S", "60") or 60)
LOSSY = {"loss": 0.02, "delay_ms": 80, "jitter_ms": 20}
FIELDS = ("send_path", "peer_on_direct", "direct_state", "phase", "attempt", "attempts_started", "attempts_opened",
          "attempts_never_opened", "direct_end_reason", "last_end", "next_attempt_in_ms", "rtt_ms", "open_ms",
          "retransmitted_frames", "retransmitted_bytes", "duplicates_received", "direct_data_bytes",
          "direct_data_received", "relay_data_received", "relay_wire_bytes", "direct_wire_bytes", "unacked_bytes",
          "switches_to_direct", "switches_to_relay", "direct_deaths", "max_direct_inflight_bytes",
          "max_relay_inflight_bytes", "ended", "end_reason")


def side_env(lab, side: str) -> dict[str, str]:
    info = lab.info()["sides"][side]
    return {"K2C_DIRECT_LOOPBACK": "1", "K2C_DIRECT_BIND": info["bind"], "K2C_DIRECT_SRFLX_ONLY": "1",
            "K2C_STUN": info["stun"]}


class Sampler:
    """Reads both ends of each host-joiner link now and then; keeps a compact history."""

    def __init__(self, host, joiners: dict[str, tuple[int, object]]):
        self.host = host
        self.joiners = joiners            # name -> (host's peer number, game)
        self.begin = time.monotonic()
        self.samples: list[dict] = []
        self.heartbeat_max = {}

    def take(self) -> dict:
        t = round(time.monotonic() - self.begin, 2)
        hs = path_state(self.host)
        sample = {"t": t, "host_shows_direct": hs.get("shows_direct")}
        for name, (peer, game) in self.joiners.items():
            js = path_state(game)
            mine, theirs = peer_of(hs, peer) or {}, peer_of(js, 0) or {}
            sample[name] = {"host": {k: mine.get(k) for k in FIELDS}, "joiner": {k: theirs.get(k) for k in FIELDS},
                            "joiner_shows_direct": js.get("shows_direct")}
        for name, game in [("host", self.host)] + [(n, g) for n, (_, g) in self.joiners.items()]:
            net = game.net_state()
            sample.setdefault("net", {})[name] = {k: net.get(k) for k in ("state", "heartbeat_age", "messages_dropped", "relay_rtt_ms",
                                                                    "heartbeat_rtt_ms")}
            age = net.get("heartbeat_age") or 0
            self.heartbeat_max[name] = max(self.heartbeat_max.get(name, 0), age)
            if net.get("state") != "Connected":
                raise AssertionError(f"{name} left the session: {net.get('state')}/{net.get('last_error')}")
        self.samples.append(sample)
        return sample

    def paths(self, name: str) -> tuple[str | None, str | None]:
        last = self.samples[-1][name]
        return last["host"]["send_path"], last["joiner"]["send_path"]


class Player:
    """The client walks back and forth and pays now and then: traffic both ways."""

    def __init__(self, game):
        self.game = game
        self.step = 0
        self.last = 0.0

    def nudge(self) -> None:
        if time.monotonic() - self.last < 4:
            return
        self.last = time.monotonic()
        self.step += 1
        self.game.request("input", move=(1 if self.step % 4 in (1, 2) else -1), gallop=self.step % 3 == 0,
                          pay=self.step % 2 == 0, seconds=4)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
@unittest.skipUnless(RUN_NAT, "the NAT emulator run has its own suite: `python -m k2c test multiplayer-nat`")
class NatPlay(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import natlab, rtc
        if rtc.built_library("windows-x64") is None:
            raise unittest.SkipTest("k2c_rtc.dll has not been built (python -m k2c rtc build --target windows-x64)")
        from k2c.relaydev import LocalRelay
        cls.r = {}
        cls.error = None
        cls.lab = natlab.NatLab({"host": "symmetric", "client": "symmetric", "watcher": "port-restricted"},
                                block=BLOCK, control=("127.0.0.1", 0), seed=BLOCK).start()
        cls.control = natlab.Control(cls.lab.control_address)
        cls.relay = LocalRelay.start(name="direct-nat", env={"K2C_RELAY_METRICS": "1"})
        cls.pool = _Pool()
        cls.sampler = None
        cls.begin = time.monotonic()
        try:
            cls._run()
        except Exception as error:
            cls.error = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            try:
                cls.r["emulator"] = cls.lab.status()
            except Exception as error:  # noqa: BLE001
                cls.r["emulator"] = f"{type(error).__name__}: {error}"
            try:
                cls._report()
            finally:
                cls.pool.close()
                cls.relay.stop()
                cls.control.close()
                cls.lab.stop()

    # ---- the run ---------------------------------------------------------------------------------

    @classmethod
    def _wait(cls, condition, timeout: float, what: str, interval: float = 0.25) -> float:
        """Sample until condition(sample) holds; returns the seconds it took."""
        start = time.monotonic()
        while True:
            sample = cls.sampler.take()
            cls.player.nudge()
            if condition(sample):
                return time.monotonic() - start
            if time.monotonic() - start > timeout:
                raise AssertionError(f"timed out after {timeout:.0f} s waiting for {what}; last sample {json.dumps(sample)[:1500]}")
            time.sleep(interval)

    @classmethod
    def _play(cls, seconds: float, interval: float = 1.0) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            cls.sampler.take()
            cls.player.nudge()
            time.sleep(interval)

    @classmethod
    def _run(cls):
        r = cls.r
        lab, control = cls.lab, cls.control
        url = cls.relay.url
        H = cls.pool.start("nat-host", "Hosty", side_env(lab, "host"))
        C = cls.pool.start("nat-client", "Clienty", side_env(lab, "client"))
        W = cls.pool.start("nat-watcher", "Watchy", side_env(lab, "watcher"))
        r["boot_s"] = round(time.monotonic() - cls.begin, 1)
        for game in (H, C, W):
            game.new_game()
        code = H.host(url)["code"]
        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        H.rulers_invulnerable(True)
        peer = path_state(H)["links"]["peers"][0]["peer"]
        cls.sampler = Sampler(H, {"client": (peer, C)})
        cls.player = Player(C)
        H.hash_stream(2.0)
        r["host_links_options"] = {k: path_state(H)["links"].get(k) for k in ("bind", "stun", "offer_host", "library")}
        cls.marks = {}

        def mark(name):
            cls.marks[name] = round(time.monotonic() - cls.sampler.begin, 2)

        # 1. symmetric with symmetric: nothing can open; the game stays on the relay.
        mark("symmetric_start")
        cls._play(SYMMETRIC_S)
        mark("symmetric_end")
        window = cls.sampler.samples
        r["symmetric"] = {
            "seconds": SYMMETRIC_S,
            "send_paths": sorted({s["client"]["host"]["send_path"] for s in window} | {s["client"]["joiner"]["send_path"] for s in window}),
            "shows_direct": sorted({bool(s["host_shows_direct"]) for s in window} | {bool(s["client"]["joiner_shows_direct"]) for s in window}),
            "phases": sorted({s["client"]["host"]["phase"] for s in window}),
            "last": window[-1]["client"],
            "heartbeat_max": dict(cls.sampler.heartbeat_max),
            "emulator_links": {k: v for k, v in lab.status()["links"].items() if k in ("host>client", "client>host")},
        }

        # 2. both port-restricted from now on (their NATs restart); the host tries again.
        for side in ("host", "client"):
            control.call("nat", side=side, type="port-restricted")
        cls._wait(lambda s: s["client"]["host"]["phase"] in ("None", None, "none"), 60, "the running attempt to end")
        mark("port_restricted_retry")
        r["retry_reply"] = H.request("net_path", what="retry", peer=peer)
        up = cls._wait(lambda s: cls.sampler.paths("client") == ("direct", "direct"), 60, "the direct path through the NATs")
        cls._play(30)
        mark("direct_played")
        host_peer, client_peer = peer_of(path_state(H), peer), peer_of(path_state(C), 0)
        r["port_restricted"] = {
            "direct_after_s": round(up, 2), "open_ms": host_peer.get("open_ms"),
            "host_pair": pair_kinds(host_peer.get("selected_pair") or ""),
            "client_pair": pair_kinds(client_peer.get("selected_pair") or ""),
            "host_offered": host_peer.get("offered_candidates"), "client_offered": client_peer.get("offered_candidates"),
            "host_withheld": host_peer.get("withheld_why"), "client_withheld": client_peer.get("withheld_why"),
            "direct_data_bytes": [host_peer.get("direct_data_bytes"), client_peer.get("direct_data_bytes")],
            "rtt_ms": [host_peer.get("rtt_ms"), client_peer.get("rtt_ms")],
            "shows_direct": [cls.sampler.samples[-1]["host_shows_direct"], cls.sampler.samples[-1]["client"]["joiner_shows_direct"]],
        }

        # 3. silent blackholes on the open direct path.
        r["blackholes"] = []
        for name, both in (("both", True), ("host>client", False)):
            cls._wait(lambda s: cls.sampler.paths("client") == ("direct", "direct"), 120, f"direct before the {name} blackhole")
            before = cls.sampler.samples[-1]["client"]
            control.call("link", **{"from": "host", "to": "client", "blackhole": True, "both": both})
            mark(f"blackhole_{name}")
            t0 = time.monotonic()
            times = {}

            def on_relay(sample, times=times):
                host_path, client_path = sample["client"]["host"]["send_path"], sample["client"]["joiner"]["send_path"]
                now = round(time.monotonic() - t0, 2)
                if host_path == "relay":
                    times.setdefault("host", now)
                if client_path == "relay":
                    times.setdefault("client", now)
                return "host" in times and "client" in times
            cls._wait(on_relay, 60, f"the relay after the {name} blackhole", interval=0.2)
            # Hold the fault a little, then lift it and let the host's own schedule bring the path back.
            while time.monotonic() - t0 < 12:
                cls._play(1)
            control.call("link", **{"from": "host", "to": "client", "blackhole": False, "both": True})
            lifted = time.monotonic()
            mark(f"lifted_{name}")
            after = cls.sampler.take()["client"]
            back_by = "schedule"
            try:
                back = cls._wait(lambda s: cls.sampler.paths("client") == ("direct", "direct"), 80,
                                 f"the direct path back after the {name} blackhole", interval=0.5)
            except AssertionError:
                back_by = "retry"
                H.request("net_path", what="retry", peer=peer)
                cls._wait(lambda s: cls.sampler.paths("client") == ("direct", "direct"), 60,
                          f"the direct path back after the {name} blackhole (retried)", interval=0.5)
                back = time.monotonic() - lifted
            r["blackholes"].append({
                "fault": name, "relay_after_s": times, "next_attempt_in_ms_at_lift": after["host"]["next_attempt_in_ms"],
                "end_reasons": [after["host"]["direct_end_reason"], after["joiner"]["direct_end_reason"]],
                "last_end": [after["host"]["last_end"], after["joiner"]["last_end"]],
                "direct_back_after_lift_s": round(back, 1), "back_by": back_by,
                "retransmitted_frames": [after["host"]["retransmitted_frames"] - (before["host"]["retransmitted_frames"] or 0),
                                         after["joiner"]["retransmitted_frames"] - (before["joiner"]["retransmitted_frames"] or 0)],
            })

        # 4. loss and delay on every path; the watcher joins under it.
        cls._wait(lambda s: cls.sampler.paths("client") == ("direct", "direct"), 120, "direct before the loss")
        before = cls.sampler.samples[-1]["client"]
        control.call("link", **{"from": "*", "to": "*", "both": True}, **LOSSY)
        mark("lossy_start")
        start_index = len(cls.sampler.samples)
        cls._play(LOSSY_S, interval=0.5)
        lossy = cls.sampler.samples[start_index:]
        r["lossy_gauges_before_join"] = relay_gauges(cls.relay)
        mark("watcher_join")
        join_start = time.monotonic()
        mp.watch(W, url, code)
        mp.wait_until(lambda: W.net_state()["state"] == "Connected", 300, what="watcher in the world")
        r["watcher_join_s"] = round(time.monotonic() - join_start, 1)
        mark("watcher_in")
        r["lossy_gauges_after_join"] = relay_gauges(cls.relay)
        watcher_peer = [e["peer"] for e in path_state(H)["links"]["peers"] if e["peer"] != peer][0]
        cls.sampler.joiners["watcher"] = (watcher_peer, W)
        after_join_index = len(cls.sampler.samples)
        cls._play(30, interval=0.5)
        mark("lossy_end")
        after = cls.sampler.samples[-1]
        control.call("reset")
        rtts = [s["client"]["host"]["rtt_ms"] for s in lossy if (s["client"]["host"]["rtt_ms"] or -1) >= 0]
        rtts_c = [s["client"]["joiner"]["rtt_ms"] for s in lossy if (s["client"]["joiner"]["rtt_ms"] or -1) >= 0]
        clean_rtts = [s["client"]["host"]["rtt_ms"] for s in cls.sampler.samples[:start_index]
                      if s["client"]["host"]["send_path"] == "direct" and (s["client"]["host"]["rtt_ms"] or -1) >= 0]

        def net_rtts(samples, who, key):
            return [s["net"][who][key] for s in samples if (s["net"].get(who) or {}).get(key, -1) is not None
                    and s["net"][who][key] >= 0]
        clean = [s for s in cls.sampler.samples[:start_index] if s["client"]["host"]["send_path"] == "direct"]

        def share(samples, key, side):
            values = [s[key][side]["send_path"] for s in samples if key in s]
            return {path: values.count(path) for path in sorted(set(values))}
        r["lossy"] = {
            "conditions": LOSSY, "seconds": LOSSY_S,
            "client_send_path_samples": {"host": share(lossy, "client", "host"), "client": share(lossy, "client", "joiner")},
            "rtt_ms_host": _stats(rtts), "rtt_ms_client": _stats(rtts_c), "rtt_ms_clean_direct": _stats(clean_rtts),
            # The game's own heartbeat round trip (on whichever path carries it) and each side's
            # round trip to the relay, which the emulator does not touch.
            "heartbeat_rtt_ms": {who: _stats(net_rtts(lossy, who, "heartbeat_rtt_ms")) for who in ("host", "client")},
            "heartbeat_rtt_ms_clean_direct": {who: _stats(net_rtts(clean, who, "heartbeat_rtt_ms")) for who in ("host", "client")},
            "relay_rtt_ms": {who: _stats(net_rtts(lossy, who, "relay_rtt_ms")) for who in ("host", "client")},
            "retransmitted_frames": [after["client"]["host"]["retransmitted_frames"] - (before["host"]["retransmitted_frames"] or 0),
                                     after["client"]["joiner"]["retransmitted_frames"] - (before["joiner"]["retransmitted_frames"] or 0)],
            "retransmitted_bytes": [after["client"]["host"]["retransmitted_bytes"] - (before["host"]["retransmitted_bytes"] or 0),
                                    after["client"]["joiner"]["retransmitted_bytes"] - (before["joiner"]["retransmitted_bytes"] or 0)],
            "direct_deaths": [after["client"]["host"]["direct_deaths"] - (before["host"]["direct_deaths"] or 0),
                              after["client"]["joiner"]["direct_deaths"] - (before["joiner"]["direct_deaths"] or 0)],
            "watcher": {"send_path_samples_after_join": {"host": share(cls.sampler.samples[after_join_index:], "watcher", "host"),
                                                         "watcher": share(cls.sampler.samples[after_join_index:], "watcher", "joiner")},
                        "end": after.get("watcher")},
            "emulator_links": lab.status()["links"],
        }
        # The direct path's state once the conditions are gone.
        cls._play(10)
        H.hash_stream(0)
        time.sleep(6)
        r["final"] = {"host": path_state(H), "client": path_state(C), "watcher": path_state(W)}
        r["nets"] = {"host": H.net_state(), "client": C.net_state(), "watcher": W.net_state()}
        r["marks"] = cls.marks

    @classmethod
    def _report(cls):
        names = {"host": "nat-host", "client": "nat-client", "watcher": "nat-watcher"}
        host_events = cls.events.get(names["host"], [])
        others = {"client": (cls.events.get(names["client"], []), "client")}
        if cls.r.get("watcher_join_s") is not None:
            others["watcher"] = (cls.events.get(names["watcher"], []), "watcher")
        cls.hashes = hash_report(host_events, others)
        cls.report = {"error": cls.error, "seconds": round(time.monotonic() - cls.begin, 1), "hashes": cls.hashes,
                      "exceptions": {name: len(mp.exceptions(events)) for name, events in cls.events.items()},
                      "heartbeat_max": cls.sampler.heartbeat_max if cls.sampler else {},
                      **{k: v for k, v in cls.r.items() if k not in ("final",)},
                      "final_links": {name: (status.get("links") or {}).get("peers") for name, status in cls.r.get("final", {}).items()},
                      "samples": cls.sampler.samples if cls.sampler else []}
        REPORTS.mkdir(parents=True, exist_ok=True)
        cls.report_path = REPORTS / time.strftime("nat-%Y%m%d-%H%M%S.json")
        cls.report_path.write_text(json.dumps(cls.report, indent=2, default=str), encoding="utf-8")
        r = cls.r
        sym = r.get("symmetric", {})
        pr = r.get("port_restricted", {})
        holes = "; ".join(f"blackhole {b['fault']}: relay after {b['relay_after_s']} s, direct back {b['direct_back_after_lift_s']} s "
                          f"after lift ({b['back_by']})" for b in r.get("blackholes", []))
        lossy = r.get("lossy", {})
        print(f"\nSOAK_NAT: {cls.report['seconds']} s, "
              + ", ".join(f"{n} {h['pairs']} pairs/{h['mismatches']} mismatches" for n, h in cls.hashes.items())
              + f"; symmetric: paths {sym.get('send_paths')}, attempts {((sym.get('last') or {}).get('host') or {}).get('attempts_started')}"
              f"; port-restricted: direct after {pr.get('direct_after_s')} s ({pr.get('host_pair')})"
              f"; {holes}; lossy: host sent {lossy.get('client_send_path_samples', {}).get('host')}, link rtt "
              f"{_median(lossy.get('rtt_ms_host'))} ms (clean {_median(lossy.get('rtt_ms_clean_direct'))}), game heartbeat rtt "
              f"{_median((lossy.get('heartbeat_rtt_ms') or {}).get('host'))} ms (clean "
              f"{_median((lossy.get('heartbeat_rtt_ms_clean_direct') or {}).get('host'))}), relay rtt "
              f"{_median((lossy.get('relay_rtt_ms') or {}).get('host'))} ms, "
              f"watcher joined in {r.get('watcher_join_s')} s; error {cls.error}; report {cls.report_path}", flush=True)

    # ---- checks ---------------------------------------------------------------------------------

    def test_ran_to_the_end(self):
        self.assertIsNone(self.error, self.error)

    def test_every_hash_pair_matches(self):
        for name, h in self.hashes.items():
            self.assertEqual(h["mismatches"], 0, f"{name}: {h['detail'][:3]}")
            self.assertGreaterEqual(h["pairs"], 10, name)

    def test_no_exception_nothing_dropped_no_link_ended(self):
        self.assertEqual(self.report["exceptions"], {name: 0 for name in self.report["exceptions"]})
        for name, net in self.r.get("nets", {}).items():
            self.assertEqual(net.get("messages_dropped"), 0, name)
            self.assertEqual(net.get("state"), "Connected", name)
        for name, peers in self.report["final_links"].items():
            for entry in peers or []:
                self.assertFalse(entry.get("ended"), f"{name}: {entry.get('end_reason')}")

    def test_symmetric_stays_on_the_relay_without_stalling(self):
        sym = self.r.get("symmetric")
        self.assertIsNotNone(sym, self.error)
        self.assertEqual(sym["send_paths"], ["relay"])
        self.assertEqual(sym["shows_direct"], [False])
        self.assertGreaterEqual(sym["last"]["host"]["attempts_started"], 1)
        self.assertEqual(sym["last"]["host"]["attempts_opened"], 0)
        for name, age in sym["heartbeat_max"].items():
            self.assertLess(age, 10, name)

    def test_port_restricted_goes_direct_on_server_reflexive_candidates(self):
        pr = self.r.get("port_restricted")
        self.assertIsNotNone(pr, self.error)
        for side in ("host", "client"):
            entries = [e for e in (pr[f"{side}_offered"] or "").split(",") if e]
            self.assertTrue(entries, side)
            self.assertTrue(all(e.endswith(" srflx") for e in entries), f"{side}: {entries}")
        self.assertTrue(all(b and b > 0 for b in pr["direct_data_bytes"]), pr["direct_data_bytes"])

    def test_blackholes_go_to_the_relay_and_back(self):
        holes = self.r.get("blackholes", [])
        self.assertEqual(len(holes), 2, self.error)
        for hole in holes:
            # The link's rule: 4 s of silence with the relay showing the peer alive, 20 s at most.
            for side, seconds in hole["relay_after_s"].items():
                self.assertLess(seconds, 21, f"{hole['fault']} {side}")

    def test_watcher_joined_under_loss(self):
        self.assertIsNotNone(self.r.get("watcher_join_s"), self.error)
        self.assertEqual(self.r["nets"]["watcher"]["state"], "Connected")


def _median(stats: dict | None):
    return None if not stats else stats["median"]


def _stats(values: list) -> dict | None:
    if not values:
        return None
    ordered = sorted(values)
    return {"n": len(values), "min": ordered[0], "median": statistics.median(ordered), "max": ordered[-1],
            "p90": ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]}


if __name__ == "__main__":
    unittest.main()
