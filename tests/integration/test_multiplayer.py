# SPDX-License-Identifier: AGPL-3.0-or-later
"""Online co-op on the desktop rig: a local relay, headless host and client instances.

``MultiplayerSessions`` drives one scripted scenario through three instances (host H, clients A
and B) and checks each step: hosting, a wrong code, joining, a full room, the state hash and its
deliberate-divergence hook, a client leaving, a new client, the host leaving, joining a new room.
``MultiplayerSoak`` plays a session for ``K2C_MP_MINUTES`` minutes (default 15) at a raised time
scale and compares paired state hashes; it writes ``work/multiplayer/soak-*.json``.

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1); skips cleanly when
the game copy, the Unity editor or Go is missing.
"""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.integration import mp_support as mp

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "work" / "multiplayer"


class _Instances:
    """Starts named instances and always cleans up (quit, then kill)."""

    def __init__(self):
        self.instances = {}
        self.games = {}

    def start(self, name: str, player: str):
        instance = mp.launch(name, player)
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


def _state(game) -> dict:
    return game.net_state()


def _home(game):
    """The game's state once a client that lost its session is back on its own: the game returns
    to its title screen (where its own campaign continues), or plays its own campaign."""
    state = game.state()
    if state["program_state"] == "ShowingSplash":
        return state
    if state["program_state"] == "RunningGame" and state["game_state"] == "Playing":
        return state
    return None


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class MultiplayerSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="sessions")
        cls.pool = _Instances()
        cls.results = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.results["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _scenario(cls):
        r = cls.results
        url = cls.relay.url
        H = cls.pool.start("mp-H", "Hosty")
        A = cls.pool.start("mp-A", "Alice")
        B = cls.pool.start("mp-B", "Bob")
        for game in (H, A, B):
            game.new_game()
        # A client that loses its host goes back to its own saved campaign (the title screen when
        # it has none), so the clients save theirs first.
        for game in (A, B):
            game.save()

        r["ext_ping"] = H.request("ext_ping", note="x")
        r["host"] = H.host(url)
        code = r["host"]["code"]
        r["host_state"] = _state(H)

        # A wrong (well-formed, unused) code; the client must stay usable.
        wrong = "222222" if code != "222222" else "333333"
        r["wrong_code"] = A.join(url, wrong, check=False)
        r["after_wrong"] = _state(A)
        r["after_wrong_ping"] = A.ping()
        r["after_wrong_game"] = A.state()

        # A joins for real.
        r["join_a"] = A.join(url, code)
        mp.wait_until(lambda: _state(H)["state"] == "Connected", 60, what="host Connected")
        r["host_connected"] = _state(H)
        r["client_connected"] = _state(A)

        # B into the full room.
        r["full"] = B.join(url, code, check=False)
        r["after_full"] = _state(B)
        r["after_full_game"] = B.state()

        # State hash: paired samples agree; a perturbed client makes them disagree.
        H.hash_stream(0.5)
        mp.wait_until(lambda: len(mp.pair_samples(H.events, A.events)) >= 6, 60, what="6 hash pairs")
        before = mp.pair_samples(H.events, A.events)
        r["pairs_before"] = [(h["seq"], h["hash"], c["hash"]) for h, c in before]
        r["perturb"] = A.perturb("days")
        last_seq = before[-1][0]["seq"]
        mp.wait_until(lambda: len([p for p in mp.pair_samples(H.events, A.events) if p[0]["seq"] > last_seq + 1]) >= 3,
                      60, what="pairs after the perturbation")
        after = [p for p in mp.pair_samples(H.events, A.events) if p[0]["seq"] > last_seq + 1]
        r["pairs_after"] = [(h["seq"], h["hash"], c["hash"], mp.differing(h, c)) for h, c in after]
        H.hash_stream(0)

        # The client leaves; the host keeps hosting and takes a new client.
        r["leave_a"] = A.leave()
        mp.wait_until(lambda: _state(H)["state"] == "Hosting" and _state(H)["peers"] == 0, 60, what="host back to Hosting")
        r["host_after_a_left"] = _state(H)
        r["host_game_after_a_left"] = H.state()
        r["a_game_after_leave"] = mp.wait_until(lambda: _home(A), 180, what="A back in its own game")
        r["join_b"] = B.join(url, code)
        mp.wait_until(lambda: _state(H)["state"] == "Connected", 60, what="host Connected to B")
        r["host_with_b"] = _state(H)

        # The host leaves; B handles the disconnect and joins a new room.
        r["leave_h"] = H.leave()
        r["b_after_host_left"] = mp.wait_until(lambda: (lambda s: s if s["state"] in ("Failed", "Idle") else None)(_state(B)),
                                               60, what="B notices the host left")
        r["b_game_after_host_left"] = mp.wait_until(lambda: _home(B), 180, what="B back in its own game")
        r["host2"] = H.host(url)
        r["join_b2"] = B.join(url, r["host2"]["code"])
        r["b2_state"] = _state(B)
        r["games"] = {name: game.state() for name, game in (("H", H), ("A", A), ("B", B))}

    def result(self, key):
        if key not in self.results:
            self.fail(f"scenario did not reach '{key}': {self.results.get('scenario_error')}")
        return self.results[key]

    def test_extension_command(self):
        reply = self.result("ext_ping")
        self.assertTrue(reply["ok"])
        self.assertGreater(reply["line_length"], 10)
        self.assertTrue([e for e in self.events["mp-H"] if e.get("event") == "ext_ping"])

    def test_host_gets_a_code_and_hosts(self):
        reply = self.result("host")
        self.assertEqual(len(reply["code"]), 6)
        self.assertEqual(reply["state"], "Hosting")
        state = self.result("host_state")
        self.assertTrue(state["is_host"])
        self.assertTrue(state["allows_android"], "the platform allow-list patch is not active")

    def test_wrong_code_is_room_not_found_and_client_stays_usable(self):
        reply = self.result("wrong_code")
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "room_not_found")
        self.assertEqual(self.result("after_wrong")["last_error"], "room_not_found")
        self.assertTrue(self.result("after_wrong_ping")["ok"])
        self.assertEqual(self.result("after_wrong_game")["game_state"], "Playing")

    def test_join_reaches_play(self):
        reply = self.result("join_a")
        self.assertEqual(reply["state"], "Connected")
        self.assertEqual(reply["game_state"], "NetworkClientPlaying")
        self.assertEqual(reply["remote_name"], "Hosty")
        host = self.result("host_connected")
        self.assertEqual(host["peers"], 1)
        self.assertTrue(host["caught_up"])
        self.assertEqual(host["remote_name"], "Alice")

    def test_second_client_gets_room_full(self):
        reply = self.result("full")
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "room_full")
        self.assertEqual(self.result("after_full_game")["game_state"], "Playing")

    def test_hash_pairs_match(self):
        pairs = self.result("pairs_before")
        self.assertGreaterEqual(len(pairs), 6)
        for seq, host, client in pairs:
            self.assertEqual(host, client, f"sample {seq}")

    def test_divergence_hook_makes_the_comparison_fail(self):
        self.assertIn("days", self.result("perturb")["detail"])
        after = self.result("pairs_after")
        mismatched = [entry for entry in after if entry[1] != entry[2]]
        self.assertTrue(mismatched, f"no mismatch after the perturbation: {after}")
        self.assertIn("days", mismatched[0][3])

    def test_client_leaving_keeps_the_host_running(self):
        state = self.result("host_after_a_left")
        self.assertEqual(state["state"], "Hosting")
        self.assertTrue(state["is_host"])
        self.assertEqual(self.result("host_game_after_a_left")["game_state"], "Playing")
        self.assertIn(self.result("a_game_after_leave")["program_state"], ("ShowingSplash", "RunningGame"))
        self.assertEqual(self.result("join_b")["state"], "Connected")
        self.assertEqual(self.result("host_with_b")["remote_name"], "Bob")

    def test_host_leaving_is_handled_and_client_can_join_again(self):
        self.assertIn(self.result("b_after_host_left")["last_error"], ("host_left", "disconnected"))
        self.assertIn(self.result("b_game_after_host_left")["program_state"], ("ShowingSplash", "RunningGame"))
        # B joins the new room from wherever the disconnect left it (normally the title screen).
        self.assertEqual(self.result("join_b2")["state"], "Connected")
        self.assertEqual(self.result("join_b2")["game_state"], "NetworkClientPlaying")

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.results, self.results.get("scenario_error"))
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
@unittest.skipUnless(mp.SOAK, mp.SOAK_SKIP_REASON)
class MultiplayerSoak(unittest.TestCase):
    MINUTES = float(os.environ.get("K2C_MP_MINUTES", "15") or 15)
    TIME_SCALE = float(os.environ.get("K2C_MP_TIMESCALE", "8") or 8)
    INTERVAL = 2.0            # seconds between hash samples
    POLL = 10.0               # seconds between progress polls

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="soak")
        cls.pool = _Instances()
        cls.error = None
        cls.polls = []
        try:
            cls._soak()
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
    def _soak(cls):
        url = cls.relay.url
        H = cls.pool.start("mp-soak-host", "Hosty")
        C = cls.pool.start("mp-soak-client", "Clienty")
        H.new_game()
        C.new_game()
        code = H.host(url)["code"]
        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        # Nobody steers the monarchs, so without this the night attacks take both crowns within a
        # few days and the campaign ends. Raise the speed only now: the game resets the host's
        # speed when the client has caught up.
        cls.invulnerable = H.rulers_invulnerable(True)
        H.timescale(cls.TIME_SCALE)
        H.hash_stream(cls.INTERVAL)
        cls.start_day = H.state()["day"]
        end = time.monotonic() + cls.MINUTES * 60
        while time.monotonic() < end:
            time.sleep(cls.POLL)
            for name in cls.pool.instances:
                if not cls.pool.instances[name].running():
                    raise AssertionError(f"{name} exited during the soak")
            hs, cs = H.state(), C.state()
            hn, cn = H.net_state(), C.net_state()
            cls.polls.append({"t": round(time.monotonic() - (end - cls.MINUTES * 60), 1),
                              "host": {k: hs[k] for k in ("day", "night", "game_state", "time_scale", "exceptions_logged")},
                              "client": {k: cs[k] for k in ("day", "night", "game_state", "time_scale", "exceptions_logged")},
                              "host_net": {k: hn[k] for k in ("state", "peers", "heartbeat_age", "relay_rtt_ms")},
                              "client_net": {k: cn[k] for k in ("state", "peers", "heartbeat_age", "relay_rtt_ms")}})
            if hn["state"] != "Connected" or cn["state"] != "Connected":
                raise AssertionError(f"session dropped: host {hn['state']}/{hn['last_error']}, "
                                     f"client {cn['state']}/{cn['last_error']}")
        H.hash_stream(0)
        time.sleep(2 * cls.INTERVAL)
        cls.final = {"host": H.state(), "client": C.state(), "host_net": H.net_state(), "client_net": C.net_state()}

    @classmethod
    def _report(cls):
        host_events = cls.events.get("mp-soak-host", [])
        client_events = cls.events.get("mp-soak-client", [])
        pairs = mp.pair_samples(host_events, client_events)
        mismatches = [{"seq": h["seq"], "day": h["day"], "night": h["night"], "host": h["hash"], "client": c["hash"],
                       "components": mp.differing(h, c)} for h, c in pairs if h["hash"] != c["hash"]]
        diag = {}
        for h, c in pairs:
            for name in mp.differing(h, c, everything=True):
                diag[name] = diag.get(name, 0) + 1
        final = getattr(cls, "final", {})
        cls.report = {
            "minutes": cls.MINUTES, "time_scale": cls.TIME_SCALE, "sample_interval_s": cls.INTERVAL,
            "error": cls.error,
            "rulers_invulnerable": (getattr(cls, "invulnerable", None) or {}).get("detail"),
            "pairs_compared": len(pairs), "mismatches": len(mismatches), "mismatch_detail": mismatches[:20],
            "distinct_hashes": len({h["hash"] for h, _ in pairs}),
            "components": pairs[-1][0]["components"] if pairs else [],
            "diagnostic_disagreements": diag,
            "days": {"start": getattr(cls, "start_day", None),
                     "host_end": final.get("host", {}).get("day"), "client_end": final.get("client", {}).get("day")},
            "nights_sampled": len({h["day"] for h, _ in pairs if h["night"]}),
            # Greed on the island at once (the game's pools call them trolls), host side.
            "greed_max": max([sum(int(v) for k, v in mp.components(h).items()
                                  if k.startswith(("pool.Troll", "pool.Greed", "pool.Boss", "pool.CrownStealer")))
                              for h, _ in pairs] or [0]),
            "pool_max": {k: max(int(mp.components(h).get(k, 0)) for h, _ in pairs)
                         for k in sorted({k for h, _ in pairs for k in mp.components(h) if k.startswith("pool.")})
                         if any(int(mp.components(h).get(k, 0)) for h, _ in pairs)},
            "host": {k: final.get("host_net", {}).get(k) for k in
                     ("bytes_sent", "bytes_received", "messages_sent", "messages_received", "messages_dropped",
                      "relay_rtt_ms", "heartbeat_rtt_ms", "heartbeat_age")},
            "client": {k: final.get("client_net", {}).get(k) for k in
                       ("bytes_sent", "bytes_received", "messages_sent", "messages_received", "messages_dropped",
                        "relay_rtt_ms", "heartbeat_rtt_ms", "heartbeat_age")},
            "exceptions": {name: len(mp.exceptions(events)) for name, events in cls.events.items()},
            "max_heartbeat_age": max([max(p["host_net"]["heartbeat_age"], p["client_net"]["heartbeat_age"])
                                      for p in cls.polls] or [None]),
            "polls": cls.polls,
        }
        REPORTS.mkdir(parents=True, exist_ok=True)
        path = REPORTS / time.strftime("soak-%Y%m%d-%H%M%S.json")
        path.write_text(json.dumps(cls.report, indent=2), encoding="utf-8")
        cls.report_path = path
        days = cls.report["days"]
        print(f"\nSOAK: {cls.MINUTES:g} min x{cls.TIME_SCALE:g}: {len(pairs)} pairs, {len(mismatches)} mismatches, "
              f"{cls.report['distinct_hashes']} distinct hashes, days {days['start']}->{days['host_end']} "
              f"(client {days['client_end']}), {cls.report['nights_sampled']} nights sampled, "
              f"up to {cls.report['greed_max']} greed at once, "
              f"host sent {cls.report['host']['bytes_sent']} B / client sent {cls.report['client']['bytes_sent']} B, "
              f"relay RTT {cls.report['host']['relay_rtt_ms']} ms, report {path}", flush=True)

    def test_soak_ran_to_the_end(self):
        self.assertIsNone(self.error, self.error)

    def test_every_pair_matches(self):
        self.assertEqual(self.report["mismatches"], 0, self.report["mismatch_detail"][:5])

    def test_enough_pairs_were_compared(self):
        expected = int(self.MINUTES * 60 / self.INTERVAL * 0.5)
        self.assertGreaterEqual(self.report["pairs_compared"], max(10, expected))

    def test_hash_changed_over_time(self):
        self.assertGreater(self.report["distinct_hashes"], 3)
        days = self.report["days"]
        self.assertGreater(days["host_end"], days["start"])
        self.assertEqual(days["host_end"], days["client_end"])

    def test_nights_passed(self):
        self.assertGreaterEqual(self.report["nights_sampled"], 2 if self.MINUTES >= 10 else 1)
        self.assertGreater(self.report["greed_max"], 0, "no greed was ever on the island (no night attack sampled)")

    def test_no_exceptions_and_heartbeat_alive(self):
        self.assertEqual(self.report["exceptions"], {name: 0 for name in self.report["exceptions"]})
        self.assertIsNotNone(self.report["max_heartbeat_age"])
        self.assertLess(self.report["max_heartbeat_age"], 10.0)
        self.assertEqual(self.report["host"]["messages_dropped"], 0)
        self.assertEqual(self.report["client"]["messages_dropped"], 0)


if __name__ == "__main__":
    unittest.main()
