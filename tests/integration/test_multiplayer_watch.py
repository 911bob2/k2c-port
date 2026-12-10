# SPDX-License-Identifier: AGPL-3.0-or-later
"""Watching on the desktop rig: a third participant in a co-op session (docs/port/multiplayer.md,
"Watching"). A local relay, headless host H, playing client C and watcher W.

``WatchSessions`` drives one scripted scenario and checks each step: the watcher joins before
the player and waits, joins the world once the player has, sees both monarchs with the second one
following the real player, cannot act, its hashes match the host's like the player's; it leaves
and comes back through the network panel's offer to watch; the player leaving sends it home; the
host leaving too; its own save is never touched.
``WatchSoak`` plays host, client and watcher for ``K2C_MP_MINUTES`` minutes (default 15) at a
raised time scale while the client moves and pays, and compares both remote peers' hashes with
the host's; it writes ``work/multiplayer/soak3-*.json``.

Runs only through ``python -m k2c test multiplayer`` (K2C_RUN_MULTIPLAYER=1); skips cleanly when
the game copy, the Unity editor or Go is missing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import time
import unittest
from pathlib import Path

from tests.integration import mp_support as mp
from tests.integration.test_multiplayer import _Instances

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "work" / "multiplayer"
GZIP_MAGIC = bytes((0x1F, 0x8B))


def _home(game):
    """A game back on its own: its title screen, or playing its own campaign."""
    state = game.state()
    if state["program_state"] == "ShowingSplash":
        return state
    if state["program_state"] == "RunningGame" and state["game_state"] == "Playing":
        return state
    return None


def _save_digest(instance) -> dict[str, str]:
    """Every file of the instance's save folder with its SHA-256."""
    folder = instance.save_file.parent
    if not folder.is_dir():
        return {}
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def _own_world(instance) -> dict:
    """Which campaign the save holds: their number, and the first one's start time and world seed."""
    try:
        raw = instance.save_file.read_bytes()
        text = (gzip.decompress(raw) if raw[:2] == GZIP_MAGIC else raw).decode("utf-8")
        data = json.loads(text)
    except (OSError, ValueError) as error:
        return {"error": str(error)}
    campaigns = data.get("campaigns") or []
    # The world component's data is a JSON string inside the save, so its quotes are escaped.
    seed = re.search(r'cachedSeed\\?":(-?\d+)', text)
    return {"campaigns": len(campaigns),
            "started": campaigns[0].get("realStartDateTime") if campaigns else None,
            "seed": seed.group(1) if seed else None}


def _view(state: dict) -> dict:
    return {k: state.get(k) for k in ("role", "state", "last_error", "peers", "watchers", "watcher_phase", "p1_x", "p2_x",
                                      "p2_active", "p2_local_authority", "p2_sends_sync", "camera_target",
                                      "input_target", "messages_withheld", "messages_dropped",
                                      "watcher_upstream_dropped", "heartbeat_age")}


def _matching(pairs) -> list:
    return [(h["seq"], h["hash"], o["hash"], mp.differing(h, o)) for h, o in pairs]


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class WatchSessions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="watch")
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
    def _pairs(cls, H, other, role, count, after=0, timeout=90):
        mp.wait_until(lambda: len([p for p in mp.pair_samples(H.events, other.events, role) if p[0]["seq"] > after]) >= count,
                      timeout, what=f"{count} {role} hash pairs")
        return [p for p in mp.pair_samples(H.events, other.events, role) if p[0]["seq"] > after]

    @classmethod
    def _scenario(cls):
        r = cls.results
        url = cls.relay.url
        H = cls.pool.start("mp-wH", "Hosty")
        C = cls.pool.start("mp-wC", "Clienty")
        W = cls.pool.start("mp-wW", "Watchy")
        for game in (H, C, W):
            game.new_game()
        # Both go back to their own campaign when the session ends, so they save it first.
        for game in (C, W):
            game.save()
        w_instance = cls.pool.instances["mp-wW"]
        r["w_save_before"] = _save_digest(w_instance)
        r["w_world_before"] = _own_world(w_instance)

        code = H.host(url)["code"]

        # Order 1: the watcher comes first and waits for a player.
        r["watch_early"] = mp.watch(W, url, code)
        r["host_with_waiting_watcher"] = H.net_state()
        r["join_c"] = C.join(url, code)
        mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher in the world")
        r["w_watching"] = W.net_state()
        r["w_watching_game"] = W.state()
        # Like a joining player, the game saved the watcher's own campaign when it left it to join.
        r["w_save_watching"] = _save_digest(w_instance)
        r["h_with_both"] = H.net_state()
        r["c_with_watcher"] = C.net_state()

        # Hashes of both remote peers against the host's.
        H.hash_stream(0.5)
        r["pairs_c"] = _matching(cls._pairs(H, C, "client", 6))
        r["pairs_w"] = _matching(cls._pairs(H, W, "watcher", 6))

        # Player two on the watcher follows the real player.
        start = {"c": C.net_state()["p2_x"], "w": W.net_state()["p2_x"]}
        C.request("input", move=1, seconds=4)
        time.sleep(6)
        r["p2_moved"] = {"start": start, "c": C.net_state()["p2_x"], "w": W.net_state()["p2_x"], "h": H.net_state()["p2_x"]}

        # The watcher cannot act: its input moves nothing anywhere.
        before = {"h": H.net_state(), "w": W.net_state()}
        r["w_input"] = W.request("input", move=-1, gallop=True, pay=True, seconds=4)
        time.sleep(6)
        after = {"h": H.net_state(), "w": W.net_state()}
        r["w_input_effect"] = {side: {k: (before[side][k], after[side][k]) for k in ("p1_x", "p2_x")} for side in before}
        last = mp.pair_samples(H.events, W.events, "watcher")[-1][0]["seq"]
        r["pairs_w_after_input"] = _matching(cls._pairs(H, W, "watcher", 4, after=last))
        r["w_after_input"] = W.net_state()
        H.hash_stream(0)

        # The watcher leaves; the session of host and player goes on; its own game is back.
        r["w_leave"] = W.leave()
        mp.wait_until(lambda: H.net_state()["watchers"] == 0, 60, what="host without watcher")
        r["h_after_w_left"] = H.net_state()
        r["c_after_w_left"] = C.net_state()
        r["w_home_1"] = mp.wait_until(lambda: _home(W), 180, what="watcher back in its own game")
        r["w_save_after_leave"] = _save_digest(w_instance)
        r["w_world_after_leave"] = _own_world(w_instance)

        # Order 2: the watcher comes back through the network panel: it types the code, the room has
        # its player, the panel offers to watch, the player says OK.
        if W.state()["program_state"] == "ShowingSplash":
            W.request("continue_game", timeout=300)
        W.request("net_ui", action="open", wait=60)
        W.request("net_ui", action="connect", text=url, wait=30)  # the player's relay, as a player types it
        W.request("net_ui", action="dismiss", wait=30)
        r["w_ui_connect"] = W.request("net_ui", action="connect", text=code.lower(), wait=30)
        r["w_ui_offer"] = mp.wait_until(lambda: (lambda s: s if s["dialog_open"] and s["watch_offer"] else None)(
            W.request("net_ui", action="state")), 60, what="the offer to watch")
        r["w_ui_ok"] = W.request("net_ui", action="dismiss", wait=30)
        mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher back in the world")
        r["w_rejoined"] = W.net_state()
        r["w_rejoined_panel"] = W.request("net_ui", action="state")
        H.hash_stream(0.5)
        last = (mp.pair_samples(H.events, W.events, "watcher") or [({"seq": 0}, None)])[-1][0]["seq"]
        r["pairs_w_rejoined"] = _matching(cls._pairs(H, W, "watcher", 6, after=last))
        H.hash_stream(0)

        # The player leaves: nothing to watch any more, the watcher is sent home.
        r["c_leave"] = C.leave()
        r["w_after_player_left"] = mp.wait_until(
            lambda: (lambda s: s if s["state"] in ("Failed", "Idle") else None)(W.net_state()), 60, what="watcher sent home")
        r["w_home_2"] = mp.wait_until(lambda: _home(W), 180, what="watcher back in its own game")
        mp.wait_until(lambda: H.net_state()["state"] == "Hosting" and H.net_state()["watchers"] == 0, 60,
                      what="host alone again")
        r["h_alone"] = H.net_state()
        r["c_home"] = mp.wait_until(lambda: _home(C), 180, what="player back in its own game")

        # Both come back (player first this time), then the host leaves: both are sent home.
        r["join_c2"] = C.join(url, code)
        r["watch_late"] = mp.watch(W, url, code)
        mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher in the world again")
        r["w_watching_2"] = W.net_state()
        r["h_leave"] = H.leave()
        r["w_after_host_left"] = mp.wait_until(
            lambda: (lambda s: s if s["state"] in ("Failed", "Idle") else None)(W.net_state()), 60, what="watcher notices")
        r["c_after_host_left"] = mp.wait_until(
            lambda: (lambda s: s if s["state"] in ("Failed", "Idle") else None)(C.net_state()), 60, what="player notices")
        r["w_home_3"] = mp.wait_until(lambda: _home(W), 180, what="watcher home after the host left")
        r["c_home_3"] = mp.wait_until(lambda: _home(C), 180, what="player home after the host left")
        r["w_save_after_all"] = _save_digest(w_instance)
        r["w_world_after_all"] = _own_world(w_instance)
        r["games"] = {name: game.state() for name, game in (("H", H), ("C", C), ("W", W))}

    def result(self, key):
        if key not in self.results:
            self.fail(f"scenario did not reach '{key}': {self.results.get('scenario_error')}")
        return self.results[key]

    def test_watcher_first_waits_for_the_player(self):
        reply = self.result("watch_early")
        self.assertEqual((reply["state"], reply["role"]), ("Waiting", "Watcher"))
        host = self.result("host_with_waiting_watcher")
        self.assertEqual((host["state"], host["peers"], host["watchers"], host["watcher_phase"]), ("Hosting", 0, 1, "Waiting"))
        self.assertEqual(self.result("join_c")["state"], "Connected")

    def test_watcher_is_in_the_world_without_a_monarch_of_its_own(self):
        w = self.result("w_watching")
        self.assertEqual((w["role"], w["state"], w["peers"]), ("Watcher", "Connected", 1), _view(w))
        self.assertTrue(w["is_client"] and w["caught_up"], _view(w))
        self.assertTrue(w["p2_active"], "the second monarch is shown")
        self.assertFalse(w["p2_local_authority"], "the watcher does not own player two")
        self.assertFalse(w["p2_sends_sync"], "the watcher does not send player two's position")
        self.assertEqual(w["camera_target"], "Player 1", "the camera follows the host's monarch")
        self.assertEqual(w["input_target"], "", "input goes nowhere")
        self.assertEqual(self.result("w_watching_game")["game_state"], "NetworkClientPlaying")
        h = self.result("h_with_both")
        self.assertEqual((h["state"], h["peers"], h["watchers"], h["watcher_phase"]), ("Connected", 1, 1, "Live"), _view(h))
        self.assertEqual(h["remote_name"], "Clienty", "the host game's one client is the player")
        c = self.result("c_with_watcher")
        self.assertTrue(c["p2_local_authority"], "the player still owns player two")
        self.assertEqual(c["camera_target"], "Player 2")

    def test_hashes_of_player_and_watcher_match_the_host(self):
        for key in ("pairs_c", "pairs_w", "pairs_w_after_input", "pairs_w_rejoined"):
            pairs = self.result(key)
            self.assertGreaterEqual(len(pairs), 4, key)
            for seq, host, other, diff in pairs:
                self.assertEqual(host, other, f"{key} sample {seq}: {diff}")

    def test_second_monarch_follows_the_real_player(self):
        moved = self.result("p2_moved")
        self.assertGreater(moved["c"] - moved["start"]["c"], 2.0, f"the player did not move: {moved}")
        self.assertLess(abs(moved["w"] - moved["c"]), 1.0, f"watcher's player two is not where the player is: {moved}")
        self.assertLess(abs(moved["h"] - moved["c"]), 1.0, moved)

    def test_watcher_cannot_act(self):
        self.assertTrue(self.result("w_input")["ok"])
        for side, values in self.result("w_input_effect").items():
            for name, (before, after) in values.items():
                self.assertLess(abs(after - before), 0.5, f"{side} {name} moved: {before} -> {after}")
        h = self.result("h_after_w_left")
        self.assertEqual(h["messages_dropped"], 0)
        w = self.result("w_after_input")
        self.assertEqual(w["messages_dropped"], 0)

    def test_watcher_leaving_keeps_the_session(self):
        h, c = self.result("h_after_w_left"), self.result("c_after_w_left")
        self.assertEqual((h["state"], h["peers"], h["watchers"]), ("Connected", 1, 0), _view(h))
        self.assertEqual(c["state"], "Connected")
        self.assertIn(self.result("w_home_1")["program_state"], ("ShowingSplash", "RunningGame"))

    def test_panel_offers_to_watch_and_rejoins(self):
        offer = self.result("w_ui_offer")
        self.assertTrue(offer["watch_offer"])
        self.assertIn("WATCH", offer["status"])
        self.assertEqual(self.result("w_rejoined")["role"], "Watcher")
        panel = self.result("w_rejoined_panel")
        self.assertTrue(panel["status"].startswith("WATCHING HOSTY"), panel["status"])

    def test_player_leaving_sends_the_watcher_home(self):
        w = self.result("w_after_player_left")
        self.assertEqual((w["state"], w["last_error"]), ("Failed", "player_left"))
        self.assertIn(self.result("w_home_2")["program_state"], ("ShowingSplash", "RunningGame"))
        h = self.result("h_alone")
        self.assertEqual((h["state"], h["peers"], h["watchers"]), ("Hosting", 0, 0))

    def test_host_leaving_sends_both_home(self):
        self.assertEqual(self.result("join_c2")["state"], "Connected")
        self.assertEqual(self.result("watch_late")["role"], "Watcher")
        self.assertEqual(self.result("w_watching_2")["state"], "Connected")
        self.assertIn(self.result("w_after_host_left")["last_error"], ("host_left", "disconnected"))
        self.assertIn(self.result("c_after_host_left")["last_error"], ("host_left", "disconnected"))
        self.assertIn(self.result("w_home_3")["program_state"], ("ShowingSplash", "RunningGame"))

    def test_watcher_save_keeps_its_own_campaign(self):
        self.assertTrue(self.result("w_save_before"), "the watcher saved its own campaign first")
        # Nothing is written while watching or on the way home ...
        self.assertEqual(self.result("w_save_after_leave"), self.result("w_save_watching"))
        # ... and the save holds the watcher's own single campaign throughout.
        before = self.result("w_world_before")
        self.assertEqual(before["campaigns"], 1, before)
        self.assertIsNotNone(before["seed"], before)
        self.assertEqual(self.result("w_world_after_leave"), before)
        self.assertEqual(self.result("w_world_after_all"), before)

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.results, self.results.get("scenario_error"))
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
@unittest.skipUnless(mp.SOAK, mp.SOAK_SKIP_REASON)
class WatchSoak(unittest.TestCase):
    MINUTES = float(os.environ.get("K2C_MP_MINUTES", "15") or 15)
    TIME_SCALE = float(os.environ.get("K2C_MP_TIMESCALE", "8") or 8)
    INTERVAL = 2.0            # seconds between hash samples
    POLL = 10.0               # seconds between progress polls (and new client input)
    NAMES = {"host": "mp-soak3-host", "client": "mp-soak3-client", "watcher": "mp-soak3-watcher"}

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="soak3")
        cls.pool = _Instances()
        cls.error = None
        cls.polls = []
        cls.inputs = 0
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
        H = cls.pool.start(cls.NAMES["host"], "Hosty")
        C = cls.pool.start(cls.NAMES["client"], "Clienty")
        W = cls.pool.start(cls.NAMES["watcher"], "Watchy")
        for game in (H, C, W):
            game.new_game()
        code = H.host(url)["code"]
        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        cls.invulnerable = H.rulers_invulnerable(True)
        H.timescale(cls.TIME_SCALE)
        # The watcher arrives into a running, sped-up session.
        mp.watch(W, url, code)
        mp.wait_until(lambda: W.net_state()["state"] == "Connected", 240, what="watcher in the world")
        H.hash_stream(cls.INTERVAL)
        cls.start_day = H.state()["day"]
        begin = time.monotonic()
        end = begin + cls.MINUTES * 60
        step = 0
        while time.monotonic() < end:
            # The player walks back and forth around the camp and pays now and then.
            step += 1
            C.request("input", move=(1 if step % 4 in (1, 2) else -1), gallop=step % 3 == 0, pay=step % 2 == 0,
                      seconds=cls.POLL - 2)
            cls.inputs += 1
            time.sleep(cls.POLL)
            for name, instance in cls.pool.instances.items():
                if not instance.running():
                    raise AssertionError(f"{name} exited during the soak")
            states = {role: cls.pool.games[name].state() for role, name in cls.NAMES.items()}
            nets = {role: cls.pool.games[name].net_state() for role, name in cls.NAMES.items()}
            cls.polls.append({"t": round(time.monotonic() - begin, 1),
                              **{role: {k: states[role][k] for k in ("day", "night", "game_state", "time_scale", "exceptions_logged")}
                                 for role in states},
                              **{role + "_net": {k: nets[role][k] for k in ("state", "peers", "watchers", "heartbeat_age",
                                                                            "relay_rtt_ms", "p1_x", "p2_x")}
                                 for role in nets}})
            if any(nets[role]["state"] != "Connected" for role in nets):
                raise AssertionError("session dropped: " + ", ".join(f"{role} {n['state']}/{n['last_error']}" for role, n in nets.items()))
        C.request("input", move=0, seconds=0)
        H.hash_stream(0)
        time.sleep(2 * cls.INTERVAL + 2)
        cls.final = {role: cls.pool.games[name].state() for role, name in cls.NAMES.items()}
        cls.final_net = {role: cls.pool.games[name].net_state() for role, name in cls.NAMES.items()}

    @classmethod
    def _peer_report(cls, role, host_events, events):
        pairs = mp.pair_samples(host_events, events, role)
        mismatches = [{"seq": h["seq"], "day": h["day"], "night": h["night"], "host": h["hash"], role: o["hash"],
                       "components": mp.differing(h, o)} for h, o in pairs if h["hash"] != o["hash"]]
        diag = {}
        for h, o in pairs:
            for name in mp.differing(h, o, everything=True):
                diag[name] = diag.get(name, 0) + 1
        return pairs, {"pairs_compared": len(pairs), "mismatches": len(mismatches), "mismatch_detail": mismatches[:20],
                       "diagnostic_disagreements": diag}

    @classmethod
    def _report(cls):
        host_events = cls.events.get(cls.NAMES["host"], [])
        peers, all_pairs = {}, {}
        for role in ("client", "watcher"):
            all_pairs[role], peers[role] = cls._peer_report(role, host_events, cls.events.get(cls.NAMES[role], []))
        host_pairs = all_pairs["client"] or all_pairs["watcher"]
        final = getattr(cls, "final", {})
        final_net = getattr(cls, "final_net", {})
        net_keys = ("bytes_sent", "bytes_received", "messages_sent", "messages_received", "messages_dropped",
                    "messages_withheld", "relay_rtt_ms", "heartbeat_rtt_ms", "heartbeat_age", "watcher_bytes_sent",
                    "watcher_messages_copied", "watcher_max_queue", "watcher_upstream_dropped",
                    "despawns_left_to_stream", "p1_x", "p2_x")
        cls.report = {
            "clients": 2,
            "roles": {name: role for role, name in cls.NAMES.items()},
            "minutes": cls.MINUTES, "time_scale": cls.TIME_SCALE, "sample_interval_s": cls.INTERVAL,
            "error": cls.error,
            "rulers_invulnerable": (getattr(cls, "invulnerable", None) or {}).get("detail"),
            "client_inputs": cls.inputs,
            "pairs_compared": sum(p["pairs_compared"] for p in peers.values()),
            "mismatches": sum(p["mismatches"] for p in peers.values()),
            "peers": peers,
            "distinct_hashes": len({h["hash"] for h, _ in host_pairs}),
            "components": host_pairs[-1][0]["components"] if host_pairs else [],
            "days": {"start": getattr(cls, "start_day", None),
                     **{role + "_end": final.get(role, {}).get("day") for role in cls.NAMES}},
            "nights_sampled": len({h["day"] for h, _ in host_pairs if h["night"]}),
            "greed_max": max([sum(int(v) for k, v in mp.components(h).items()
                                  if k.startswith(("pool.Troll", "pool.Greed", "pool.Boss", "pool.CrownStealer")))
                              for h, _ in host_pairs] or [0]),
            "coins_max": max([int(mp.components(h).get(k, 0)) for h, _ in host_pairs for k in mp.components(h)
                              if k.startswith("pool.Coin")] or [0]),
            "net": {role: {k: final_net.get(role, {}).get(k) for k in net_keys} for role in cls.NAMES},
            "exceptions": {name: len(mp.exceptions(events)) for name, events in cls.events.items()},
            "max_heartbeat_age": max([max(p[role + "_net"]["heartbeat_age"] for role in cls.NAMES) for p in cls.polls] or [None]),
            "polls": cls.polls,
        }
        REPORTS.mkdir(parents=True, exist_ok=True)
        path = REPORTS / time.strftime("soak3-%Y%m%d-%H%M%S.json")
        path.write_text(json.dumps(cls.report, indent=2), encoding="utf-8")
        cls.report_path = path
        days = cls.report["days"]
        c, w = peers["client"], peers["watcher"]
        print(f"\nSOAK3: {cls.MINUTES:g} min x{cls.TIME_SCALE:g}, host + client + watcher: "
              f"client {c['pairs_compared']} pairs / {c['mismatches']} mismatches, "
              f"watcher {w['pairs_compared']} pairs / {w['mismatches']} mismatches, "
              f"{cls.report['distinct_hashes']} distinct hashes, days {days['start']}->{days['host_end']} "
              f"(client {days['client_end']}, watcher {days['watcher_end']}), {cls.report['nights_sampled']} nights sampled, "
              f"up to {cls.report['greed_max']} greed at once, {cls.inputs} client inputs, "
              f"host sent {cls.report['net']['host']['bytes_sent']} B (watcher {cls.report['net']['host']['watcher_bytes_sent']} B), "
              f"report {path}", flush=True)

    def test_soak_ran_to_the_end(self):
        self.assertIsNone(self.error, self.error)

    def test_report_records_both_peers(self):
        self.assertEqual(self.report["clients"], 2)
        self.assertEqual(sorted(self.report["roles"].values()), ["client", "host", "watcher"])

    def test_every_pair_matches_for_both_peers(self):
        for role, peer in self.report["peers"].items():
            self.assertEqual(peer["mismatches"], 0, f"{role}: {peer['mismatch_detail'][:5]}")

    def test_enough_pairs_were_compared_for_both_peers(self):
        expected = int(self.MINUTES * 60 / self.INTERVAL * 0.5)
        for role, peer in self.report["peers"].items():
            self.assertGreaterEqual(peer["pairs_compared"], max(10, expected), role)

    def test_hash_and_days_changed_alike(self):
        self.assertGreater(self.report["distinct_hashes"], 3)
        days = self.report["days"]
        self.assertGreater(days["host_end"], days["start"])
        self.assertEqual(days["host_end"], days["client_end"])
        self.assertEqual(days["host_end"], days["watcher_end"])

    def test_nights_passed(self):
        self.assertGreaterEqual(self.report["nights_sampled"], 2 if self.MINUTES >= 10 else 1)
        self.assertGreater(self.report["greed_max"], 0, "no greed was ever on the island (no night attack sampled)")

    def test_second_monarch_matches_the_player_at_the_end(self):
        net = self.report["net"]
        self.assertLess(abs(net["watcher"]["p2_x"] - net["client"]["p2_x"]), 1.0, net)
        self.assertLess(abs(net["watcher"]["p1_x"] - net["host"]["p1_x"]), 1.0, net)

    def test_no_exceptions_and_heartbeat_alive(self):
        self.assertEqual(self.report["exceptions"], {name: 0 for name in self.report["exceptions"]})
        self.assertIsNotNone(self.report["max_heartbeat_age"])
        self.assertLess(self.report["max_heartbeat_age"], 10.0)
        for role in ("host", "client", "watcher"):
            self.assertEqual(self.report["net"][role]["messages_dropped"], 0, role)
        self.assertEqual(self.report["net"]["host"]["watcher_upstream_dropped"], 0)


if __name__ == "__main__":
    unittest.main()
