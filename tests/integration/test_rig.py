# SPDX-License-Identifier: AGPL-3.0-or-later
"""Desktop rig: boot the patched game headless, drive it over the automation channel.

Needs the user's game copy (macOS depot) and the Unity editor; skips cleanly without them.
It boots real game instances (about a minute), so it runs only through `python -m k2c test rig`
(which sets K2C_RUN_RIG=1), not as part of the general integration suite.
"""
import os
import shutil
import unittest

RUN = os.environ.get("K2C_RUN_RIG") == "1"


def _prerequisites() -> str | None:
    if shutil.which("dotnet") is None:
        return ".NET SDK not installed"
    from k2c.steam import find_copy
    from k2c.unity import UnityEditor, data_unity_version
    from k2c.androidsdk import ToolError
    copy = find_copy()
    if copy is None or copy.macos_managed is None:
        return "the game's macOS depot is not on this machine (Steam: download_depot 701160 701162)"
    try:
        UnityEditor.locate(data_unity_version(copy.macos_data))
    except ToolError as error:
        return f"Unity editor missing: {str(error).splitlines()[0]}"
    return None


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test rig`")
class RigCampaign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.rig_module = rig
        cls.before = rig.real_game_footprint()
        cls.rig = rig.build_rig("macos")
        cls.instance = rig.launch(cls.rig, "test-campaign", automation=True)
        cls.game = None
        try:
            cls.game = cls.instance.client(timeout=90)
            cls.boot = cls.game.events[0]
            cls.initial = cls.game.state()
            cls.new_game = cls.game.new_game()
            cls.timescale = cls.game.timescale(20)
            cls.before_skip = cls.game.state()
            cls.day_before = cls.before_skip["day"]
            # 30 in-game hours in 2-hour steps, noting day/night after each step.
            cls.samples = [(cls.day_before, cls.before_skip["night"], cls.before_skip["clock"])]
            for _ in range(15):
                cls.skip = cls.game.skip_time(2)
                cls.samples.append((cls.skip["day"], cls.skip["night"], cls.skip["clock"]))
            cls.after_skip = cls.game.state()
            cls.saved = cls.game.save()
            cls.quit_reply = cls.game.quit()
            cls.exit_code = cls.instance.wait(60)
        except Exception:
            cls.tearDownClass()
            raise
        cls.events = cls.game.events

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "game", None) is not None:
            cls.game.close()
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()

    def test_boot_event_reports_the_mod_and_isolation(self):
        self.assertEqual(self.boot["event"], "boot")
        self.assertEqual(self.boot["protocol"], 1)
        self.assertEqual(self.boot["platform"], "WindowsPlayer")
        self.assertEqual(self.boot["game_version"], "2.5.0")
        self.assertEqual(os.path.normcase(self.boot["data_dir"]), os.path.normcase(str(self.instance.data_dir)))
        # Mod code reaches private game members (Rewired hook depends on it).
        self.assertNotIn("Exception", self.boot["access"])

    def test_initial_state_is_sane(self):
        self.assertTrue(self.initial["ok"])
        self.assertFalse(self.initial["game_running"])
        self.assertEqual(self.initial["mod_version"], self.boot["mod_version"])
        self.assertGreaterEqual(self.initial["frame"], 0)

    def test_new_game_runs_on_the_default_biome(self):
        self.assertEqual(self.new_game["program_state"], "RunningGame")
        self.assertEqual(self.new_game["game_state"], "Playing")
        self.assertEqual(self.new_game["biome"], 0)
        self.assertEqual(self.new_game["day"], 1)

    def test_time_advances_across_a_night(self):
        self.assertEqual(self.timescale["time_scale"], 20)
        self.assertGreater(self.skip["day"], self.day_before)
        self.assertGreater(self.after_skip["day"], self.day_before)
        days = [e["day"] for e in self.events if e["event"] == "day"]
        self.assertTrue(days, "no day event")
        # Daylight, then a night, then daylight again on a later day.
        flags = [night for _, night, _ in self.samples]
        first_day = flags.index(False)
        night_at = flags.index(True, first_day)
        self.assertIn(False, flags[night_at:], f"never left the night: {self.samples}")
        self.assertGreater(self.samples[-1][0], self.day_before, f"no new day: {self.samples}")

    def test_save_lands_in_the_instance_folder(self):
        self.assertTrue(self.saved["written"])
        save = self.instance.save_file
        self.assertTrue(save.is_file())
        self.assertEqual(os.path.normcase(self.saved["path"]), os.path.normcase(str(save)))
        self.assertGreater(save.stat().st_size, 1000)
        with open(save, "rb") as handle:
            self.assertEqual(handle.read(2), b"\x1f\x8b", "save is not gzip")

    def test_preferences_land_in_the_instance_folder(self):
        import json
        prefs = json.loads((self.instance.data_dir / "prefs.json").read_text(encoding="utf-8"))
        self.assertTrue(prefs.get("keys"), "no preference was written")
        self.assertEqual(len(prefs["keys"]), len(prefs["kinds"]))

    def test_quit_exits_cleanly(self):
        self.assertTrue(self.quit_reply["ok"])
        self.assertEqual(self.exit_code, 0)

    def test_no_exceptions_were_logged(self):
        self.assertEqual(self.after_skip["exceptions_logged"], 0)
        self.assertFalse([e for e in self.events if e["event"] == "log_error" and e.get("type") == "Exception"])

    def test_engine_and_game_stay_offline(self):
        log = self.instance.read_log()
        self.assertNotIn("Curl error", log)
        self.assertNotIn("Uploading Crash Report", log)
        self.assertIn("[K2C] audio muted", log)

    def test_real_game_state_is_untouched(self):
        self.assertEqual(self.rig_module.real_game_footprint(), self.before)


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test rig`")
class AutomationGateInTheGame(unittest.TestCase):
    """The game is handed the token's SHA-256 (the form a device takes) and must open for the
    token only; clients that have not shown it are held to the server's limits."""

    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.rig = rig.build_rig("macos")
        cls.instance = rig.launch(cls.rig, "test-gate", automation=True, hashed_gate=True)
        cls.game = None
        try:
            cls.game = cls.instance.client(timeout=90)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "game", None) is not None:
            cls.game.close()
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()

    def connect(self, token: str):
        from k2c.automation import Client
        client = Client.connect("127.0.0.1", self.instance.port, token, timeout=20, alive=self.instance.running)
        self.addCleanup(client.close)
        return client

    def test_the_token_opens_the_channel(self):
        self.assertTrue(self.game.ping()["ok"])
        self.assertIn("(token given as a hash)", self.instance.read_log())

    def test_the_token_is_not_in_the_log(self):
        self.assertNotIn(self.instance.token, self.instance.read_log())

    def test_what_the_game_was_given_does_not_open_it(self):
        from k2c.automation import AutomationError, gate_value
        given = gate_value(self.instance.port, self.instance.token)
        for wrong in (given, given.split(":", 1)[1], given.split("=", 1)[1], "wrong", ""):
            with self.assertRaises(AutomationError, msg=wrong):
                self.connect(wrong)
        self.assertTrue(self.game.ping()["ok"], "the accepted client was dropped")

    def test_commands_sent_with_a_wrong_token_are_not_run(self):
        import json
        import socket
        before = self.game.state()
        with socket.create_connection(("127.0.0.1", self.instance.port), timeout=5) as sock:
            sock.sendall(b'{"token": "wrong"}\n{"id": 1, "cmd": "timescale", "value": 7}\n{"id": 2, "cmd": "quit"}\n')
            sock.settimeout(10)
            received = b""
            try:
                while chunk := sock.recv(4096):
                    received += chunk
            except OSError:
                pass
        replies = [json.loads(line) for line in received.decode("utf-8", "replace").splitlines() if line.strip()]
        self.assertEqual([reply.get("error") for reply in replies], ["bad token"])
        self.assertTrue(self.instance.running(), "the game quit on an unauthenticated client's word")
        self.assertEqual(self.game.state()["time_scale"], before["time_scale"])

    def test_a_client_that_says_nothing_is_dropped(self):
        import socket
        import time
        with socket.create_connection(("127.0.0.1", self.instance.port), timeout=5) as sock:
            sock.settimeout(20)
            started = time.monotonic()
            try:
                data = sock.recv(16)
            except ConnectionError:
                data = b""
            waited = time.monotonic() - started
        self.assertEqual(data, b"")
        self.assertLess(waited, 15, "the silent connection was kept")
        self.assertTrue(self.game.ping()["ok"])


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test rig`")
class RigParallel(unittest.TestCase):
    def test_three_instances_boot_side_by_side(self):
        missing = _prerequisites()
        if missing:
            self.skipTest(missing)
        from k2c import rig
        built = rig.existing_rig() if (rig.RIG_DIR / "base" / "k2c-rig.json").is_file() else rig.build_rig("macos")
        instances = [rig.launch(built, f"test-parallel-{n}", automation=True) for n in range(3)]
        clients = []
        try:
            for instance in instances:
                clients.append(instance.client(timeout=90))
            dirs = set()
            for client in clients:
                self.assertTrue(client.ping()["ok"])
                dirs.add(os.path.normcase(client.state()["data_dir"]))
            self.assertEqual(len(dirs), 3)
            for client in clients:
                client.quit()
            for instance in instances:
                self.assertEqual(instance.wait(60), 0)
        finally:
            for client in clients:
                client.close()
            for instance in instances:
                instance.kill()


if __name__ == "__main__":
    unittest.main()
