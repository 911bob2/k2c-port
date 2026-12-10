# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser build in Firefox: boot, a new campaign, riding, a night, a save kept across a restart.

Firefox is steered through the game's automation channel alone (``k2c.webfirefox``), so this
says whether the game runs there; it does not look at the page (no console, no frame times).
Runs through ``python -m k2c test web-firefox`` (K2C_RUN_WEB=1); needs Firefox and a build in
``dist/web``. Writes ``work/reports/web-firefox.json``.
"""
import json
import os
import time
import unittest
from pathlib import Path

from tests.integration import web_support as web

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "work" / "reports" / "web-firefox.json"
RUN_TOOLS = os.environ.get("K2C_RUN_WEB_BROWSER") == "1"


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class FirefoxCampaign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import webfirefox
        from k2c.androidsdk import ToolError
        try:
            firefox = webfirefox.find_firefox()
        except ToolError as error:
            raise unittest.SkipTest(str(error))
        cls.version = webfirefox.version(firefox)
        cls.instance = webfirefox.launch(web.site(), "web-firefox", {"K2C_PLAYER_NAME": "Fox"})
        cls.record = {"firefox": cls.version}
        try:
            started = time.monotonic()
            game = cls.instance.client(timeout=600)
            cls.record["seconds_to_boot"] = round(time.monotonic() - started, 1)
            cls.boot = game.events[0]
            cls.initial = game.state()
            cls.new_game = game.new_game(timeout=600)
            game.rulers_invulnerable(True)
            cls.start = game.request("player")
            game.request("input", move=1, gallop=True, pay=False, seconds=4)
            web.wait_until(lambda: abs(game.request("player")["x"] - cls.start["x"]) > 2, 20, what="the monarch moved")
            cls.rode = game.request("player")
            game.timescale(20)
            cls.day_before = game.state()["day"]
            cls.samples = []
            for _ in range(15):
                step = game.skip_time(2)
                cls.samples.append((step["day"], step["night"]))
            game.timescale(1)
            cls.after_night = game.state()
            cls.saved = game.save(timeout=90)
            game.quit()                              # stores the settings and syncs the files to IndexedDB
            # The reply to quit comes before the files are stored; the game closes the channel when
            # they are, and only then may the browser be stopped.
            web.wait_until(lambda: game.closed, 30, what="the game closed its channel after storing its files")
            cls.instance.stop()
            # Same profile, new browser: what the page stored is all that is left of the campaign.
            cls.instance.start()
            game = cls.instance.client(timeout=600)
            cls.continued = game.request("continue_game", timeout=600)
            cls.after_restart = game.state()
            cls.record.update(boot=cls.boot, days=[cls.day_before, cls.after_night["day"], cls.after_restart["day"]],
                              rode=abs(cls.rode["x"] - cls.start["x"]),
                              exceptions=[cls.after_night["exceptions_logged"], cls.after_restart["exceptions_logged"]])
        except Exception as error:
            cls.record["error"] = f"{type(error).__name__}: {error}"
            cls.tearDownClass()
            raise
        finally:
            REPORT.parent.mkdir(parents=True, exist_ok=True)
            REPORT.write_text(json.dumps(cls.record, indent=2, default=str), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()
            cls.instance = None

    def test_the_game_boots_and_says_where(self):
        self.assertEqual(self.boot["event"], "boot")
        self.assertEqual(self.boot["platform"], "WebGLPlayer")
        self.assertFalse(self.initial["game_running"])

    def test_a_new_campaign_starts_and_the_monarch_rides(self):
        self.assertEqual(self.new_game["game_state"], "Playing")
        self.assertEqual(self.new_game["day"], 1)
        self.assertGreater(abs(self.rode["x"] - self.start["x"]), 2)

    def test_a_night_passes(self):
        self.assertIn(True, [night for _, night in self.samples], f"no night in {self.samples}")
        self.assertGreater(self.after_night["day"], self.day_before)

    def test_the_save_is_kept_across_a_restart_of_the_browser(self):
        self.assertTrue(self.saved["written"])
        self.assertEqual(self.continued["program_state"], "RunningGame")
        self.assertEqual(self.after_restart["day"], self.after_night["day"])

    def test_no_exceptions(self):
        self.assertEqual(self.after_night["exceptions_logged"], 0)
        self.assertEqual(self.after_restart["exceptions_logged"], 0)


#: A page that plays the game's part of the automation dial-out (docs/port/automation.md, "In a
#: browser"): it dials the runner, waits for the token line and answers with a boot event. It
#: counts its visits in IndexedDB, where the game's files live, and dials only once the count is
#: written: a finished IndexedDB transaction outlives the browser being killed, which other page
#: storage need not.
STAND_IN = """<!DOCTYPE html><meta charset="utf-8"><title>stand-in</title><script>
var query = new URLSearchParams(location.search);
var gate = query.get('K2C_AUTOMATION') || '';
function dial(visits) {
  var socket = new WebSocket('ws://127.0.0.1:' + gate.split(':')[0] + '/k2c-automation');
  socket.onmessage = function (message) {
    var line = JSON.parse(message.data);
    if (line.token !== undefined) {
      socket.send(JSON.stringify({event: 'boot', platform: 'stand-in', agent: navigator.userAgent, visits: visits,
                                  autostart: query.get('K2C_AUTOSTART'),
                                  webgl2: !!document.createElement('canvas').getContext('webgl2')}));
    }
  };
}
var open = indexedDB.open('k2c-stand-in', 1);
open.onupgradeneeded = function () { open.result.createObjectStore('counts'); };
open.onsuccess = function () {
  var change = open.result.transaction('counts', 'readwrite');
  var store = change.objectStore('counts');
  var read = store.get('visits');
  var visits = 0;
  read.onsuccess = function () { visits = (read.result || 0) + 1; store.put(visits, 'visits'); };
  change.oncomplete = function () { dial(visits); };
};
</script>"""


@unittest.skipUnless(RUN_TOOLS, "starts Firefox; run with `python -m k2c test web-tools`")
class FirefoxRunner(unittest.TestCase):
    """The Firefox runner itself, against a page that stands in for the game (needs no build)."""

    def test_a_page_in_firefox_dials_in_and_the_profile_outlives_a_restart(self):
        import tempfile
        from k2c import webfirefox, webserve
        from k2c.androidsdk import ToolError
        try:
            firefox = webfirefox.find_firefox()
        except ToolError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "site"
            root.mkdir()
            (root / "index.html").write_text(STAND_IN, encoding="utf-8")
            with webserve.serve(root, port=0) as server:
                instance = webfirefox.launch(server.url, "runner", {"K2C_PLAYER_NAME": "Fox"},
                                             profiles=Path(tmp) / "profiles")
                try:
                    boot = instance.client(timeout=120).events[0]
                    self.assertIn("Firefox/", boot["agent"])
                    self.assertEqual((boot["visits"], boot["autostart"]), (1, "1"))
                    process = instance.process
                    instance.stop()
                    self.assertIsNotNone(process.poll(), "the browser is gone after stop")
                    instance.start()
                    again = instance.client(timeout=120).events[0]
                    self.assertEqual(again["visits"], 2, "the profile kept the page's storage")
                    print(f"\n  Firefox {webfirefox.version(firefox)}: {boot['agent']}; WebGL 2 {boot['webgl2']}")
                finally:
                    instance.kill()
                self.assertFalse(instance.profile.exists())


if __name__ == "__main__":
    unittest.main()
