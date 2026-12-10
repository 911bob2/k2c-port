# SPDX-License-Identifier: AGPL-3.0-or-later
"""Online co-op between the browser build and the desktop rig, through a local relay.

Two sessions, each a few minutes at a raised time scale with the state hashes of both sides
compared sample by sample, as the rig's own soak does:

* the rig hosts, the browser joins by code;
* the browser hosts, a rig instance joins by code.

Needs the rig (game copy, Unity editor), Go for the relay, Chrome and a build in ``dist/web``.
Runs through ``python -m k2c test web-coop`` (K2C_RUN_WEB=1). Writes ``work/reports/web-coop.json``.
"""
import json
import os
import time
import unittest
from pathlib import Path

from tests.integration import mp_support as mp
from tests.integration import web_support as web

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "work" / "reports" / "web-coop.json"
MINUTES = float(os.environ.get("K2C_WEB_COOP_MINUTES", "3"))
TIME_SCALE = 10
INTERVAL = 2.0
STATE_KEYS = ("day", "night", "game_state", "exceptions_logged")
NET_KEYS = ("state", "peers", "heartbeat_age", "relay_rtt_ms")


def session(host, client, relay_url: str, minutes: float, ride=None, by_default=None) -> dict:
    """Host a room on ``host``, join it from ``client``, play for ``minutes``; what happened.
    ``by_default`` is the game that is given no relay address: it has to take the one its build
    comes with (the page setting K2C_RELAY_DEFAULT in a browser)."""
    host.new_game(timeout=600)
    client.new_game(timeout=600)
    client.save(timeout=60)                         # a client that leaves goes back to its own campaign
    if host is by_default:
        hosted = host.request("host", wait=60, timeout=150)
    else:
        hosted = host.host(relay_url)
    code = hosted["code"]
    if client is by_default:
        joined = client.request("join", code=code, wait=120, timeout=420)
    else:
        joined = client.join(relay_url, code)
    default_relay = (hosted if host is by_default else joined).get("relay") if by_default is not None else None
    mp.wait_until(lambda: host.net_state()["state"] == "Connected", 60, what="host Connected")
    host.rulers_invulnerable(True)
    host.timescale(TIME_SCALE)
    host.hash_stream(INTERVAL)
    start_day = host.state()["day"]
    polls, end, started = [], time.monotonic() + minutes * 60, time.monotonic()
    while time.monotonic() < end:
        if ride is not None:
            ride.request("input", move=1 if len(polls) % 2 == 0 else -1, gallop=True, pay=False, seconds=5)
        time.sleep(5)
        host_net, client_net = host.net_state(), client.net_state()
        polls.append({"t": round(time.monotonic() - started, 1),
                      "host": {key: host.state()[key] for key in STATE_KEYS},
                      "client": {key: client.state()[key] for key in STATE_KEYS},
                      "host_net": {key: host_net[key] for key in NET_KEYS},
                      "client_net": {key: client_net[key] for key in NET_KEYS}})
        if host_net["state"] != "Connected" or client_net["state"] != "Connected":
            raise AssertionError(f"session dropped: host {host_net['state']}/{host_net.get('last_error')}, "
                                 f"client {client_net['state']}/{client_net.get('last_error')}")
    host.hash_stream(0)
    time.sleep(2 * INTERVAL)
    final = {"host": host.state(), "client": client.state()}
    pairs = mp.pair_samples(list(host.events), list(client.events))
    mismatches = [{"seq": h["seq"], "day": h["day"], "host": h["hash"], "client": c["hash"],
                   "components": mp.differing(h, c)} for h, c in pairs if h["hash"] != c["hash"]]
    left = client.leave()
    return {"code_length": len(code), "joined": joined.get("ok", True), "start_day": start_day,
            "end_day": final["host"]["day"], "client_end_day": final["client"]["day"],
            "pairs_compared": len(pairs), "mismatches": len(mismatches), "mismatch_detail": mismatches[:10],
            "distinct_hashes": len({h["hash"] for h, _ in pairs}),
            "host_exceptions": len(mp.exceptions(list(host.events))),
            "client_exceptions": len(mp.exceptions(list(client.events))),
            "max_heartbeat_age": max([max(p["host_net"]["heartbeat_age"], p["client_net"]["heartbeat_age"])
                                      for p in polls] or [None]),
            "left": left.get("ok", True), "default_relay": default_relay, "polls": polls}


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class BrowserAndRigPlayTogether(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites() or mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        from urllib.parse import urlsplit
        # The relay takes host patterns, port included (services/relay/README.md): the page's origin
        # is another port of this machine than the relay's own, so it has to be named.
        origin = urlsplit(web.site()).netloc
        cls.relay = LocalRelay.start(name="web-coop", env={"K2C_RELAY_ALLOWED_ORIGINS": origin})
        cls.results, cls.errors, cls.started = {}, {}, []
        try:
            for name, browser_hosts in (("rig_hosts", False), ("browser_hosts", True)):
                rig_instance = mp.launch(f"webcoop-rig-{name}", "Riggy")
                # The browser gets the relay only as its build's default, as a served build does.
                browser = web.launch(f"webcoop-web-{name}", player="Webby",
                                     settings={"K2C_RELAY_DEFAULT": cls.relay.url})
                cls.started += [rig_instance, browser]
                try:
                    browser.wait_state("running", timeout=600)
                    rig_game, web_game = rig_instance.client(timeout=150), browser.client(timeout=300)
                    host, client = (web_game, rig_game) if browser_hosts else (rig_game, web_game)
                    cls.results[name] = session(host, client, cls.relay.url, MINUTES, ride=web_game,
                                                by_default=web_game)
                    cls.results[name]["browser_fatal_lines"] = browser.fatal_lines()
                except Exception as error:                      # the other session still runs
                    cls.errors[name] = f"{type(error).__name__}: {error}"
                finally:
                    browser.kill()
                    rig_instance.kill()
        finally:
            cls.relay.stop()
            REPORT.parent.mkdir(parents=True, exist_ok=True)
            REPORT.write_text(json.dumps({"minutes": MINUTES, "time_scale": TIME_SCALE, "sample_interval_s": INTERVAL,
                                          "errors": cls.errors, "sessions": cls.results}, indent=2), encoding="utf-8")

    def check(self, name: str):
        self.assertNotIn(name, self.errors, self.errors.get(name))
        result = self.results[name]
        self.assertGreaterEqual(result["pairs_compared"], int(MINUTES * 60 / INTERVAL * 0.6),
                                "most of the samples the host took have a partner from the client")
        self.assertEqual(result["mismatches"], 0, result["mismatch_detail"])
        self.assertGreater(result["distinct_hashes"], 3, "the world changed while it was compared")
        self.assertGreater(result["end_day"], result["start_day"], "days passed")
        self.assertEqual((result["host_exceptions"], result["client_exceptions"]), (0, 0))
        self.assertEqual(result["browser_fatal_lines"], [])
        self.assertEqual(result["default_relay"], self.relay.url, "the browser took the relay its build comes with")

    def test_the_browser_joins_a_game_the_rig_hosts(self):
        self.check("rig_hosts")

    def test_a_rig_instance_joins_a_game_the_browser_hosts(self):
        self.check("browser_hosts")


if __name__ == "__main__":
    unittest.main()
