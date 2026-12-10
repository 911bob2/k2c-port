# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser build in desktop Chrome: boot, a new campaign, riding, a night, a save that survives a reload;
and effect sounds (coins dropped and picked up) that are heard every time.

One Chrome instance is taken through the sequence once (it takes a few minutes); the test
methods then look at what was recorded, as the desktop rig's test does. Runs through
``python -m k2c test web`` (K2C_RUN_WEB=1) and needs a build in ``dist/web``.
"""
import time
import unittest

from tests.integration import web_support as web


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class WebCampaign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.instance = web.launch("web-campaign", player="Ann")
        try:
            cls.loaded = cls.instance.wait_state("running", timeout=600)
            cls.game = cls.instance.client(timeout=300)
            cls.boot = cls.game.events[0]
            cls.boot_line = web.boot_line(cls.instance)
            cls.initial = cls.game.state()
            cls.new_game = cls.game.new_game(timeout=600)
            cls.game.rulers_invulnerable(True)
            # Riding: the game's own input path, held for a few seconds each way.
            cls.start = cls.game.request("player")
            cls.game.request("input", move=1, gallop=True, pay=False, seconds=4)
            web.wait_until(lambda: abs(cls.game.request("player")["x"] - cls.start["x"]) > 2, 20, what="the monarch moved")
            cls.rode = cls.game.request("player")
            # A night: thirty in-game hours at twenty times speed, in two-hour steps.
            cls.game.timescale(20)
            cls.day_before = cls.game.state()["day"]
            cls.samples = []
            for _ in range(15):
                step = cls.game.skip_time(2)
                cls.samples.append((step["day"], step["night"]))
            cls.game.timescale(1)
            cls.after_night = cls.game.state()
            cls.frames = cls.instance.frames(5)
            stored_before = cls.instance.storage()["done"]
            cls.saved = cls.game.save(timeout=60)
            # The game stores its files in IndexedDB by itself once its save is written; the reload
            # waits for that, as a player's reload a moment later would find it done.
            cls.stored = cls.instance.wait_stored(after=stored_before, timeout=60)
            cls.before_reload = cls.instance.numbers()
            cls.listed = cls.instance.evaluate("window.k2c.saves.list()", await_promise=True)
            cls.log_first_run = cls.instance.read_log()
            cls.fatal_first_run = cls.instance.fatal_lines()
            # The save survives a reload: same profile, same page, the engine starts from nothing.
            cls.instance.reload(timeout=120)
            cls.instance.wait_state("running", timeout=600)
            cls.game = cls.instance.client(timeout=300)
            cls.continued = cls.game.request("continue_game", timeout=600)
            cls.after_reload = cls.game.state()
            cls.fatal_second_run = cls.instance.fatal_lines()
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()
            cls.instance = None

    def test_the_page_loaded_what_the_build_lists(self):
        marks = self.loaded["marks"]
        for name in ("code", "pack", "downloaded", "play", "runtime", "running"):
            self.assertIn(name, marks)
        self.assertGreater(self.loaded["pack"]["reads"], 0, "the engine read its data through the pack")
        self.assertEqual(self.loaded["pack"]["mapped"], 0, "the engine does not map the data files into memory")
        self.assertNotIn("swiftshader", (self.loaded.get("gpu") or "").lower(), "rendered by the GPU, not in software")

    def test_boot_event_reports_the_browser(self):
        self.assertEqual(self.boot["event"], "boot")
        self.assertEqual(self.boot["platform"], "WebGLPlayer")
        self.assertEqual(self.boot["game_version"], "2.5.0")
        self.assertIn("[k2c-web] boot", self.boot_line)

    def test_a_new_campaign_starts(self):
        self.assertFalse(self.initial["game_running"])
        self.assertEqual(self.new_game["program_state"], "RunningGame")
        self.assertEqual(self.new_game["game_state"], "Playing")
        self.assertEqual(self.new_game["day"], 1)

    def test_the_monarch_rides(self):
        self.assertTrue(self.start["player"])
        self.assertGreater(abs(self.rode["x"] - self.start["x"]), 2)

    def test_a_night_passes(self):
        flags = [night for _, night in self.samples]
        self.assertIn(True, flags, f"no night in {self.samples}")
        self.assertGreater(self.after_night["day"], self.day_before, f"no new day: {self.samples}")

    def test_frames_keep_coming(self):
        self.assertGreater(len(self.frames), 100, "at least 20 frames a second over five seconds")

    def test_the_save_is_written_and_survives_a_reload(self):
        self.assertTrue(self.saved["written"])
        self.assertIsNone(self.stored["error"])
        self.assertIn("global-v35", [item["name"] for item in self.listed])
        self.assertEqual(self.continued["program_state"], "RunningGame")
        self.assertEqual(self.continued["day"], self.after_night["day"])
        self.assertEqual(self.after_reload["day"], self.after_night["day"])

    def test_sound_is_loaded_from_clip_files(self):
        audio = self.before_reload["audio"]
        self.assertIsNotNone(audio, "the sound loader was never called")
        self.assertGreater(audio["decoded"] + audio["streamed"], 0)
        self.assertEqual(audio["failed"], 0)
        self.assertEqual(audio["plain"], 0, "every clip of the data points at a file")

    def test_nothing_broke(self):
        self.assertEqual(self.fatal_first_run, [])
        self.assertEqual(self.fatal_second_run, [])
        self.assertEqual(self.after_night["exceptions_logged"], 0, self.log_first_run[-3000:])
        self.assertEqual(self.after_reload["exceptions_logged"], 0)


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class WebEffectSounds(unittest.TestCase):
    """Short sounds (a coin dropped, a coin picked up) are heard every time, not only once their
    clip happens to be decoded: the monarch drops coins and rides over them again, round after
    round, while the page counts every effect play at the Web Audio API (``web.EFFECT_PLAYS``) and
    the game reports its pools of sound emitters (``audio_pools``)."""

    ROUNDS = 8

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.instance = web.launch("web-effects", player="Ann", init_scripts=(web.EFFECT_PLAYS,))
        try:
            cls.instance.wait_state("running", timeout=600)
            game = cls.instance.client(timeout=300)
            game.new_game(timeout=600)
            game.rulers_invulnerable(True)
            web.ensure_coins(game, 30)
            time.sleep(3)
            cls.before = cls.instance.evaluate("window.__k2cEffects()")
            cls.pools_before = game.request("audio_pools")
            for index in range(cls.ROUNDS):
                game.request("input", move=0, pay=True, seconds=2.0)       # nothing payable here: coins drop
                time.sleep(2.6)
                direction = 1 if index % 2 == 0 else -1                     # ride over them: picked up again
                game.request("input", move=direction, seconds=1.5)
                time.sleep(1.9)
                game.request("input", move=-direction, seconds=1.5)
                time.sleep(1.9)
                if web.player_coins(game) < 10:
                    web.ensure_coins(game, 30)
            time.sleep(3)                                                   # the last decodes and the file names
            cls.after = cls.instance.evaluate("window.__k2cEffects()")
            cls.pools_after = game.request("audio_pools")
            cls.loader = cls.instance.numbers()["audio"]
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()
            cls.instance = None

    def test_coins_were_dropped_and_picked_up_with_their_sounds(self):
        played = {pool["name"]: pool["played"] for pool in self.pools_after["pools"]}
        earlier = {pool["name"]: pool["played"] for pool in self.pools_before["pools"]}
        coins = {name: count - earlier.get(name, 0) for name, count in played.items() if "Coin" in name}
        print(f"\n  coin sounds the game played: {coins}")
        # The game's emitters for a coin leaving the purse and one coming back (names from its data).
        self.assertGreater(coins.get("Player Drops Coin", 0), 0, f"no coin was dropped: {played}")
        self.assertGreater(coins.get("Player Picks Up Coin", 0), 0, f"no coin was picked up: {played}")
        self.assertGreater(self.after["started"] - self.before["started"], self.ROUNDS, self.after)

    def test_every_effect_play_starts_with_its_sound(self):
        print(f"\n  effect plays: {self.after['started']} started, {self.after['heard']} heard, "
              f"{self.after['silent']} silent ({self.after['silent_files']}), "
              f"{self.after['stopped_empty']} stopped before their sound came; loader {self.loader}")
        self.assertEqual(self.after["silent"], 0, f"plays that started without their sound: {self.after}")
        self.assertEqual(self.loader["failed"], 0)

    def test_no_emitter_is_held_by_a_play_that_never_ended(self):
        self.assertEqual(self.pools_after["held"], 0, self.pools_after)


if __name__ == "__main__":
    unittest.main()
