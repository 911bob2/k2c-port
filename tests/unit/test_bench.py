# SPDX-License-Identifier: AGPL-3.0-or-later
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import bench
from k2c.androidsdk import ToolError
from k2c.automation import AutomationError
from k2c.bench import Measurement, compare, frame_stats, layer_names, table


def measurement(**values) -> Measurement:
    base = dict(package="p", device={}, median_frame_ms=16.67, low_1pct_fps=55.0, memory_mb=800.0,
                cold_start_median_ms=2000.0, locked_to_refresh=False)
    base.update(values)
    return Measurement(**base)


class FrameStats(unittest.TestCase):
    def test_steady_60_hz_is_locked(self):
        stats = frame_stats([16.67] * 3000, 60.0)
        self.assertAlmostEqual(stats["median_frame_ms"], 16.67)
        self.assertAlmostEqual(stats["mean_fps"], 59.99, places=1)
        self.assertTrue(stats["locked_to_refresh"])

    def test_rare_long_frames_lower_the_one_percent_low_but_not_the_median(self):
        stats = frame_stats([16.67] * 990 + [50.0] * 10, 60.0)
        self.assertAlmostEqual(stats["median_frame_ms"], 16.67)
        self.assertAlmostEqual(stats["low_1pct_fps"], 20.0, places=1)
        self.assertFalse(stats["locked_to_refresh"], "1% of frames are late, the rate is not locked")

    def test_half_rate_is_not_locked(self):
        self.assertFalse(frame_stats([33.3] * 500, 60.0)["locked_to_refresh"])

    def test_too_few_frames_is_an_error(self):
        with self.assertRaises(ToolError):
            frame_stats([16.0] * 5, 60.0)


class LayerNames(unittest.TestCase):
    def test_new_and_old_listing_formats(self):
        new = [
            "RequestedLayerState{17e4b3 SurfaceView[a.b/a.b.Main](BLAST)#182 parentId=181}",
            "RequestedLayerState{Background for 17e4b3 SurfaceView[a.b/a.b.Main]#183 parentId=181 "
            "relativeParentId=131 z=-2147483648}",
            "RequestedLayerState{a.b/a.b.Main#131 parentId=130}",
        ]
        self.assertEqual(layer_names(chr(10).join(new)),
                         ["17e4b3 SurfaceView[a.b/a.b.Main](BLAST)#182",
                          "Background for 17e4b3 SurfaceView[a.b/a.b.Main]#183", "a.b/a.b.Main#131"])
        old = ["SurfaceView[a.b/a.b.Main](BLAST)#0", "", "StatusBar#0", ""]
        self.assertEqual(layer_names(chr(10).join(old)), ["SurfaceView[a.b/a.b.Main](BLAST)#0", "StatusBar#0"])


class Comparison(unittest.TestCase):
    def test_equal_measurements_pass(self):
        self.assertTrue(compare(measurement(), measurement())["passed"])

    def test_each_limit_is_applied_in_the_right_direction(self):
        reference = measurement()
        self.assertTrue(compare(measurement(median_frame_ms=18.0), reference)["passed"])          # +8%
        self.assertEqual(compare(measurement(median_frame_ms=18.6), reference)["failed"], ["median_frame_ms"])
        self.assertEqual(compare(measurement(low_1pct_fps=49.0), reference)["failed"], ["low_1pct_fps"])
        self.assertTrue(compare(measurement(low_1pct_fps=70.0), reference)["passed"])            # better is fine
        self.assertEqual(compare(measurement(memory_mb=961.0), reference)["failed"], ["memory_mb"])
        self.assertTrue(compare(measurement(memory_mb=600.0), reference)["passed"])
        self.assertEqual(compare(measurement(cold_start_median_ms=2501.0), reference)["failed"], ["cold_start_ms"])

    def test_locked_refresh_rate_replaces_the_frame_criteria_only(self):
        reference = measurement(median_frame_ms=8.33, low_1pct_fps=110.0)
        locked = measurement(locked_to_refresh=True)
        self.assertTrue(compare(locked, reference)["passed"])
        self.assertEqual(compare(measurement(locked_to_refresh=True, memory_mb=2000.0), reference)["failed"], ["memory_mb"])

    def test_missing_numbers_fail(self):
        result = compare(measurement(memory_mb=None), measurement())
        self.assertEqual(result["failed"], ["memory_mb"])
        self.assertIn("FAIL", table(result))

    def test_table_lists_every_metric(self):
        text = table(compare(measurement(), measurement()))
        for label in ("median frame time", "1% low", "memory", "cold start", "RESULT: PASS"):
            self.assertIn(label, text)


class FakeClient:
    def __init__(self, game):
        self.game = game

    def request(self, command, **_):
        self.game.calls.append(command)
        if command == "continue_game":
            if not self.game.has_campaign:
                from k2c.automation import AutomationError
                raise AutomationError("continue_game: the save holds no campaign to continue (the biome select is showing)")
            return {"game_state": "Playing", "day": self.game.day}
        return {"ok": True}

    def new_game(self):
        self.game.calls.append("new_game")
        self.game.has_campaign, self.game.day = True, 1
        return {"game_state": "Playing"}

    def save(self):
        self.game.calls.append("save")
        return {"written": True}


class FakePort:
    """Stands in for devicetest.Game: records starts, kills and the commands sent."""

    def __init__(self, has_campaign: bool, day: int = 4):
        self.has_campaign, self.day, self.calls = has_campaign, day, []

    def start(self):
        self.calls.append("start")
        return FakeClient(self)

    def kill(self):
        self.calls.append("kill")


class PortIsBroughtIntoACampaign(unittest.TestCase):
    def prepare(self, port):
        from unittest import mock
        from k2c import bench
        with mock.patch.object(bench.time, "sleep", lambda seconds: None):
            return bench.prepare_port_campaign(port, say=lambda *_: None)

    def test_a_saved_campaign_is_continued_saved_and_the_app_stopped(self):
        port = FakePort(has_campaign=True)
        done = self.prepare(port)
        self.assertEqual(port.calls, ["start", "continue_game", "save", "kill"])
        self.assertEqual((done["game_state"], done["day"]), ("Playing", 4))

    def test_without_a_campaign_one_is_started_and_its_monarch_chosen(self):
        port = FakePort(has_campaign=False)
        done = self.prepare(port)
        self.assertEqual(port.calls, ["start", "continue_game", "new_game", "save", "kill",
                                      "start", "continue_game", "save", "kill"])
        self.assertEqual(done["steps"], ["started a new campaign", "chose the monarch"])


class SameSceneForBoth(unittest.TestCase):
    """The port gets a new campaign when the official game had to start one."""

    def test_only_a_campaign_started_from_the_menus_counts(self):
        from k2c import bench
        self.assertTrue(bench.new_campaign_started({"taps": 3, "in_campaign": True}))
        self.assertFalse(bench.new_campaign_started({"taps": 0, "in_campaign": True}), "it was in its own campaign already")
        self.assertFalse(bench.new_campaign_started({"taps": 6, "in_campaign": False}), "it never left its menus")
        self.assertFalse(bench.new_campaign_started({"taken": "brought into its campaign by hand"}))
        self.assertFalse(bench.new_campaign_started({"error": "not in front"}))

    def aside(self, export):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from k2c import bench, saves
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        device, game = mock.Mock(), mock.Mock()
        with mock.patch.object(saves, "export_from_device", side_effect=export) as exported,                 mock.patch.object(saves, "import_to_device") as imported:
            kept = bench.set_port_saves_aside(device, "org.k2c.port", Path(folder.name), game, say=lambda *_: None)
            restored = bench.restore_port_saves(device, "org.k2c.port", kept, say=lambda *_: None) if kept else None
        return device, game, kept, exported, imported, restored

    def test_saves_are_exported_before_the_data_is_cleared_and_put_back(self):
        order = []
        device, game, kept, exported, imported, restored = self.aside(lambda *a: order.append("export"))
        device.shell.side_effect = None
        self.assertEqual(kept.name, "port-saves-before.k2csave")
        exported.assert_called_once()
        game.kill.assert_called_once()
        device.shell.assert_called_once_with("pm clear org.k2c.port")
        imported.assert_called_once_with(device, kept, "org.k2c.port")
        self.assertTrue(restored)

    def test_nothing_to_put_back_when_there_were_no_saves(self):
        from k2c import saves

        def no_saves(*_):
            raise saves.SaveError("the app has no saves yet")
        device, game, kept, _, imported, _ = self.aside(no_saves)
        self.assertIsNone(kept)
        device.shell.assert_called_once_with("pm clear org.k2c.port")     # a new campaign all the same
        imported.assert_not_called()

    def test_an_export_that_fails_leaves_the_data_alone(self):
        from k2c import saves

        def broken(*_):
            raise saves.SaveError("the saves screen did not answer")
        with self.assertRaises(saves.SaveError):
            self.aside(broken)

    def test_a_failed_restore_is_reported_not_raised(self):
        from pathlib import Path
        from unittest import mock
        from k2c import bench, saves
        said = []
        with mock.patch.object(saves, "import_to_device", side_effect=ToolError("device offline")):
            self.assertFalse(bench.restore_port_saves(mock.Mock(), "org.k2c.port", Path("kept.k2csave"), say=said.append))
        self.assertIn("kept.k2csave", said[0])


def capture(width: int, height: int, black_rows: int, header_words: int = 4) -> bytes:
    """A raw screen capture whose first ``black_rows`` rows are black and the rest a dusk blue."""
    import struct
    header = struct.pack("<III", width, height, 1) + (b"\0\0\0\0" if header_words == 4 else b"")
    rows = [bytes([0, 0, 0, 255]) * width if y < black_rows else bytes([28, 46, 58, 255]) * width
            for y in range(height)]
    return header + b"".join(rows)


class ScriptedScreen:
    """A device that shows the captures given, one per look, and records the taps."""

    def __init__(self, captures):
        self.captures, self.taps = list(captures), []

    def adb(self, *arguments, **_):
        assert arguments[:2] == ("exec-out", "screencap")
        return self.captures.pop(0) if len(self.captures) > 1 else self.captures[0]

    front = "com.example.game/com.example.Activity"

    def wait_out_foreign_dialog(self, package):
        return None

    def shell(self, command, **_):
        if command == "wm size":
            return "Physical size: 1080x2400\n"
        if "mCurrentFocus" in command:
            return "  mCurrentFocus=Window{1 u0 " + self.front + "}\n"
        self.taps.append(command)
        return ""


class MenuOrCampaign(unittest.TestCase):
    MENU = capture(240, 108, black_rows=100)        # black down to the middle of the select strip
    SCENE = capture(240, 108, black_rows=4)
    LOADING = capture(240, 108, black_rows=108)
    COVERED = capture(240, 108, black_rows=90)      # mostly black, but the strip's place is not

    def test_black_share_of_a_capture(self):
        from k2c import bench
        self.assertEqual(bench.black_share(capture(240, 108, 108)), 1.0)
        self.assertEqual(bench.black_share(capture(240, 108, 0)), 0.0)
        self.assertAlmostEqual(bench.black_share(capture(240, 108, 54)), 0.5, delta=0.02)
        self.assertEqual(bench.black_share(capture(240, 108, 108, header_words=3)), 1.0)
        with self.assertRaises(ToolError):
            bench.black_share(capture(240, 108, 54)[:-7])
        with self.assertRaises(ToolError):
            bench.black_share(b"")

    def into_campaign(self, screen, **options):
        from unittest import mock
        from k2c import bench
        with mock.patch.object(bench.time, "sleep", lambda seconds: None):
            return bench.into_campaign_by_touch(screen, "com.example.game", say=lambda *_: None, **options)

    def test_a_running_campaign_is_never_tapped(self):
        screen = ScriptedScreen([self.SCENE])
        done = self.into_campaign(screen)
        self.assertEqual(screen.taps, [])
        self.assertEqual((done["taps"], done["in_campaign"]), (0, True))

    def test_start_menus_are_tapped_through_on_the_select_strip(self):
        screen = ScriptedScreen([self.MENU, self.MENU, self.MENU, self.SCENE])
        done = self.into_campaign(screen)
        self.assertEqual(screen.taps, ["input tap 1200 1000"] * 3)      # landscape: 2400 x 1080
        self.assertEqual((done["taps"], done["in_campaign"]), (3, True))

    def test_nothing_is_judged_or_tapped_when_something_else_is_in_front(self):
        screen = ScriptedScreen([self.MENU])
        screen.front = "com.android.launcher/Launcher"
        with self.assertRaisesRegex(ToolError, "not in front"):
            self.into_campaign(screen)
        self.assertEqual(screen.taps, [])

    def test_a_menu_that_does_not_go_away_is_reported_not_tapped_forever(self):
        screen = ScriptedScreen([self.MENU])
        done = self.into_campaign(screen, looks=4)
        self.assertEqual(len(screen.taps), 4)
        self.assertFalse(done["in_campaign"])

    def test_the_strip_of_a_capture(self):
        from k2c import bench
        self.assertAlmostEqual(bench.black_share(self.MENU, bench.SELECT_STRIP), 0.5, delta=0.02)
        self.assertEqual(bench.black_share(self.LOADING, bench.SELECT_STRIP), 1.0)
        self.assertEqual(bench.black_share(self.COVERED, bench.SELECT_STRIP), 0.0)
        self.assertGreater(bench.black_share(self.COVERED), bench.MENU_BLACK)

    def test_a_loading_screen_is_waited_out_not_tapped(self):
        screen = ScriptedScreen([self.LOADING, self.LOADING, self.LOADING, self.MENU, self.LOADING, self.SCENE])
        done = self.into_campaign(screen)
        self.assertEqual(screen.taps, ["input tap 1200 1000"])
        self.assertEqual((done["taps"], done["looks"], done["in_campaign"]), (1, 5, True))

    def test_a_black_screen_with_something_else_over_the_strip_is_never_tapped(self):
        screen = ScriptedScreen([self.COVERED])
        done = self.into_campaign(screen, looks=5)
        self.assertEqual(screen.taps, [])
        self.assertEqual((done["taps"], done["looks"], done["in_campaign"]), (0, 5, False))


class TwoGamesDevice:
    """A device with both games installed: what is in front, what was asked of it, in order."""
    serial = "emulator-0000"

    def __init__(self, emulator=True):
        from k2c import bench
        self.official, self.port = bench.OFFICIAL_PACKAGE, "org.k2c.port"
        self.calls, self.front, self.emulator = [], None, emulator
        self.pids = {self.official: 100, self.port: 200}
        self.sdk = mock.Mock(adb="adb")

    def describe(self):
        return {"model": "m", "serial": self.serial, "emulator": self.emulator, "refresh_hz": 60.0}

    def installed(self, package):
        return {"version_name": "1"}

    def stop(self, package):
        self.calls.append(("stop", package))

    def launch(self, package, activity):
        self.calls.append(("start", package))
        self.front = package
        return {"TotalTime": 500 if package == self.port else 1500}

    def shell(self, command, **_):
        if command.startswith("am start -n "):
            self.front = command.split()[3].split("/")[0]
            self.calls.append(("front", self.front))
        if "mCurrentFocus" in command:
            return f"mCurrentFocus=Window{{1 u0 {self.front}/activity}}"
        return ""

    def pid(self, package):
        return self.pids[package]

    def wait_out_foreign_dialog(self, package):
        pass

    def screenshot(self, path):
        self.calls.append(("screenshot", Path(path).name))


class InTurns(unittest.TestCase):
    def test_who_goes_first_changes_every_round(self):
        self.assertEqual(bench.turns(4), [("official", "port"), ("port", "official"), ("official", "port"), ("port", "official")])
        self.assertEqual(bench.turns(0), [("official", "port")])

    BUSY = "the PC's graphics card was 90 % busy with SomeGame.exe: the emulator draws on the same card and its frames wait"

    def compare(self, device, frames=None, on_frames=None, busy=(), **options):
        """A comparison on a made-up device; ``frames`` gives each game's frame time, ``busy`` the
        rounds during which the PC behind the emulator was busy with something else."""
        frames = frames or {}
        touched = []
        self.pc_asked = []

        def pressed(load_log, windows):
            if len(windows) == 2 and len(self.pc_asked) < 100:      # one round: its two turns
                self.pc_asked.append(len(self.pc_asked) + 1)
                return [self.BUSY] if self.pc_asked[-1] in busy else []
            return [self.BUSY] if busy and len(windows) > 2 and all(n in busy for n in self.pc_asked) else []

        def capture(target, package, seconds, memory=None):
            device.calls.append(("frames", package, seconds))
            self.assertEqual(device.front, package, "frames are counted of the game in front")
            if on_frames:
                on_frames(package)
            memory.append(1100.0 if package == device.official else 750.0)
            return [frames.get(package, 16.7)] * 300, "surface of " + package, 16.67

        def touch(target, package, say=print, **_):
            touched.append(package)
            return {"taps": 0, "looks": 0, "black_share": 0.0, "in_campaign": True}

        class NoSampler:
            def __init__(self, *_, **__):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        def draws(target, package, **_):
            device.calls.append(("draws", package))
            return True

        options.setdefault("rounds", 4)
        with mock.patch.object(bench, "capture_frames", side_effect=capture), \
                mock.patch.object(bench, "into_campaign_by_touch", side_effect=touch), \
                mock.patch.object(bench, "wait_until_it_draws", side_effect=draws), \
                mock.patch.object(bench, "pc_pressed", side_effect=pressed), \
                mock.patch.object(bench.time, "sleep", lambda seconds: None), \
                mock.patch("k2c.hostload.Sampler", NoSampler):
            report = bench.run_comparison(device, Path(folder.name), prepare_port=False, say=lambda *_: None, **options)
        return report, touched, Path(folder.name)

    def test_a_round_during_which_the_pc_was_busy_is_set_aside_and_made_up_for(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, busy={1, 3})
        self.assertEqual((report["rounds"], report["rounds_counted"], report["rounds_set_aside"]), (6, [2, 4, 5, 6], [1, 3]))
        self.assertEqual((report["official"]["frames"], report["port"]["frames"]), (1200, 1200), "four rounds count")
        self.assertEqual(report["official"]["seconds"], 60.0)
        self.assertIn("measured in turns: 6 rounds of 15 s for each game", report["table"])
        self.assertIn("4 of them count, 2 are set aside because the PC behind the emulator was busy during them "
                      "(the PC's graphics card was 90 % busy with SomeGame.exe)", report["table"])
        self.assertIn("official: [59.88], 59.88, [59.88], 59.88, 59.88, 59.88 fps in its turns", report["table"])
        self.assertNotIn("NOTE:", report["table"])
        self.assertEqual([row["pc_busy"] != [] for row in report["turns"]][:6], [True, True, False, False, True, True])

    def test_frames_of_a_set_aside_round_do_not_reach_the_numbers(self):
        device = TwoGamesDevice()
        seen = []

        def frames_of(package):
            seen.append(package)

        report, _, _ = self.compare(device, busy={1}, on_frames=frames_of)
        self.assertEqual(report["rounds_counted"], [2, 3, 4, 5])
        self.assertEqual(len(seen), 10, "five rounds, two turns each")
        self.assertEqual(report["port"]["frames"], 1200)

    def test_a_pc_busy_almost_throughout_still_gives_its_calm_rounds(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, busy=set(range(1, 11)))
        self.assertEqual((report["rounds"], report["rounds_counted"]), (12, [11, 12]), "three times the rounds at most")
        self.assertEqual(report["port"]["frames"], 600)
        self.assertEqual(report["port"]["seconds"], 30.0)

    def test_a_pc_busy_throughout_counts_everything_and_says_so(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, busy=set(range(1, 100)), rounds=2)
        self.assertEqual((report["rounds"], report["rounds_counted"], report["rounds_set_aside"]), (6, [1, 2, 3, 4, 5, 6], []))
        self.assertIn("the PC behind the emulator was busy during 6 of them, too many to set aside, so all of them count",
                      report["table"])
        self.assertIn("NOTE: the PC's graphics card was 90 % busy with SomeGame.exe", report["table"])
        self.assertIn("neither got the worse minutes", report["table"])

    def test_a_phone_is_measured_for_exactly_the_rounds_asked(self):
        device = TwoGamesDevice(emulator=False)
        report, _, _ = self.compare(device, busy=set(range(1, 100)))
        self.assertEqual((report["rounds"], report["rounds_counted"], self.pc_asked), (4, [1, 2, 3, 4], []))
        self.assertNotIn("NOTE:", report["table"])
        self.assertNotIn("meanwhile", report["table"])

    def test_four_rounds_each_game_in_front_for_its_turn(self):
        device = TwoGamesDevice()
        report, touched, folder = self.compare(device)
        counted = [call[1] for call in device.calls if call[0] == "frames"]
        o, p = device.official, device.port
        self.assertEqual(counted, [o, p, p, o, o, p, p, o])
        self.assertEqual({call[2] for call in device.calls if call[0] == "frames"}, {15.0}, "60 s over four rounds")
        self.assertEqual((report["rounds"], len(report["turns"])), (4, 8))
        self.assertEqual((report["official"]["frames"], report["port"]["frames"]), (1200, 1200))
        self.assertEqual(touched, [o], "the official game is brought into its campaign once")
        self.assertIn("measured in turns: 4 rounds of 15 s for each game", report["table"])
        self.assertTrue((folder / "bench.json").is_file())

    def test_six_rounds_unless_told_otherwise(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, rounds=bench.run_comparison.__kwdefaults__["rounds"])
        self.assertEqual((report["rounds"], len(report["turns"])), (6, 12))
        self.assertEqual({call[2] for call in device.calls if call[0] == "frames"}, {10.0})

    def test_frames_are_counted_once_the_game_in_front_draws_again(self):
        device = TwoGamesDevice()
        self.compare(device)
        steps = [call[:2] for call in device.calls if call[0] in ("front", "draws", "frames")]
        first_turn = steps[steps.index(("front", device.official), 0):][:3]
        self.assertEqual(first_turn, [("front", device.official), ("draws", device.official), ("frames", device.official)])

    def test_neither_game_is_stopped_while_frames_are_counted(self):
        device = TwoGamesDevice()
        self.compare(device)
        first = next(i for i, call in enumerate(device.calls) if call[0] == "frames")
        last = max(i for i, call in enumerate(device.calls) if call[0] == "frames")
        between = [call for call in device.calls[first:last] if call[0] in ("stop", "start")]
        self.assertEqual(between, [], "both stay in memory for the whole of the turns")
        self.assertEqual([call for call in device.calls[last:] if call[0] == "stop"],
                         [("stop", device.official), ("stop", device.port)], "and both are closed at the end")

    def test_cold_starts_are_each_games_own_and_come_before_the_turns(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, cold_starts=3)
        first = next(i for i, call in enumerate(device.calls) if call[0] == "frames")
        self.assertEqual([call[1] for call in device.calls[:first] if call[0] == "start"],
                         [device.official] * 3 + [device.port] * 3)
        self.assertEqual((report["official"]["cold_start_median_ms"], report["port"]["cold_start_median_ms"]), (1500, 500))

    def test_the_numbers_are_those_of_all_turns_together(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, frames={device.official: 33.4})
        self.assertAlmostEqual(report["official"]["median_frame_ms"], 33.4)
        self.assertAlmostEqual(report["port"]["median_frame_ms"], 16.7)
        self.assertEqual((report["official"]["memory_mb"], report["port"]["memory_mb"]), (1100.0, 750.0))
        self.assertTrue(report["comparison"]["passed"])
        self.assertIn("official: 29.94, 29.94, 29.94, 29.94 fps in its turns", report["table"])

    def test_a_slower_port_fails_the_comparison(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, frames={device.port: 20.0})
        self.assertFalse(report["comparison"]["passed"])
        self.assertIn("median_frame_ms", report["comparison"]["failed"])

    def test_a_game_the_device_closed_behind_the_other_is_brought_back_and_counted(self):
        device = TwoGamesDevice()
        seen = []

        def closed_once(package):
            seen.append(package)
            if len(seen) == 2:                         # while the port has its first turn ...
                device.pids[device.official] = 101     # ... the device closes the official game behind it
        report, touched, _ = self.compare(device, on_frames=closed_once)
        self.assertEqual(report["restarts"], {"official": 1, "port": 0})
        self.assertEqual(touched, [device.official, device.official], "brought into its campaign again")
        self.assertIn("the device closed it 1 time(s) while it was behind", report["table"])

    def test_a_screenshot_of_each_at_the_end(self):
        device = TwoGamesDevice()
        self.compare(device)
        self.assertEqual([call[1] for call in device.calls if call[0] == "screenshot"], ["official.png", "port.png"])

    def test_two_rounds_when_asked(self):
        device = TwoGamesDevice()
        report, _, _ = self.compare(device, rounds=2, seconds=40)
        self.assertEqual([call[2] for call in device.calls if call[0] == "frames"], [20.0] * 4)
        self.assertEqual(report["rounds"], 2)


class ToTheFront(unittest.TestCase):
    """Putting a game in front on a device that is slow or shows a dialog about another app."""

    class Slow:
        def __init__(self, in_front_after, dialog_until=0):
            self.looks, self.in_front_after, self.dialog_until = 0, in_front_after, dialog_until
            self.starts, self.waited_out = 0, 0

        def shell(self, command, **_):
            if command.startswith("am start"):
                self.starts += 1
                return ""
            self.looks += 1
            if self.looks <= self.dialog_until:
                return "mCurrentFocus=Window{1 u0 Application Not Responding: com.android.systemui}"
            return "mCurrentFocus=Window{2 u0 org.k2c.port/activity}" if self.looks > self.in_front_after else \
                "mCurrentFocus=Window{3 u0 com.other.game/activity}"

        def wait_out_foreign_dialog(self, own):
            self.waited_out += 1

    def front(self, device, timeout=90.0):
        clock = [0.0]
        with mock.patch.object(bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                mock.patch.object(bench.time, "monotonic", lambda: clock[0]):
            bench.bring_to_front(device, "org.k2c.port", "activity", timeout=timeout)
        return clock[0]

    def test_at_once(self):
        device = self.Slow(in_front_after=0)
        self.assertEqual((self.front(device), device.starts), (0.0, 1))

    def test_a_device_that_needs_half_a_minute(self):
        device = self.Slow(in_front_after=60)
        self.assertEqual(self.front(device), 30.0)
        self.assertEqual(device.starts, 1, "it was on its way: no second request")

    def test_a_dialog_about_another_app_is_waited_out(self):
        device = self.Slow(in_front_after=6, dialog_until=6)
        self.front(device)
        self.assertGreaterEqual(device.waited_out, 6)

    def test_a_request_that_got_lost_is_made_again(self):
        device = self.Slow(in_front_after=100)
        self.front(device)
        self.assertEqual(device.starts, 2)

    def test_what_was_in_front_is_named_when_it_never_comes(self):
        device = self.Slow(in_front_after=10**6)
        with self.assertRaisesRegex(ToolError, r"did not come to the front within 90 s \(in front: .*com.other.game"):
            self.front(device)


class InTurnsWithThePortsChannel(unittest.TestCase):
    def compare(self, device, shows, rounds=2):
        """A comparison in which the port, asked before each of its turns, shows ``shows`` in order."""
        shows = list(shows)

        class Channel:
            def __init__(self, *_):
                pass

            def enable(self):
                pass

            def disable(self):
                pass

        def play(target, game, **_):
            shown = shows.pop(0) if len(shows) > 1 else shows[0]
            if isinstance(shown, Exception):
                raise shown
            return {"game_state": shown, "day": 1, "night": False, "menu_closed": False}

        def capture(target, package, seconds, memory=None):
            memory.append(800.0)
            # the port is "faster" exactly when it is not in its campaign, so a counted turn of that kind shows
            in_menu = package == device.port and self.last != "Playing"
            return [8.0 if in_menu else 16.7] * 300, "surface", 16.67

        def remember(target, game, **kwargs):
            try:
                shown = play(target, game, **kwargs)
            except Exception:
                self.last = None
                raise
            self.last = shown["game_state"]
            return shown

        class NoSampler:
            def __init__(self, *_, **__):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

        self.last = "Playing"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch("k2c.devicetest.Game", Channel), \
                mock.patch.object(bench, "prepare_port_campaign", return_value={"steps": ["continued the saved campaign"], "day": 1}), \
                mock.patch.object(bench, "back_into_play", side_effect=remember), \
                mock.patch.object(bench, "capture_frames", side_effect=capture), \
                mock.patch.object(bench, "into_campaign_by_touch", return_value={"taps": 0, "looks": 0, "in_campaign": True}), \
                mock.patch.object(bench, "wait_until_it_draws", return_value=True), \
                mock.patch.object(bench.time, "sleep", lambda seconds: None), \
                mock.patch("k2c.hostload.Sampler", NoSampler):
            return bench.run_comparison(device, Path(folder.name), rounds=rounds, say=lambda *_: None)

    def test_a_turn_in_which_the_port_was_not_in_its_campaign_does_not_count(self):
        for device in (TwoGamesDevice(), TwoGamesDevice(emulator=False)):
            with self.subTest(emulator=device.emulator):
                # asked in order: once while the campaign is prepared (if at all), then before each turn
                report = self.compare(device, ["Playing", "Menu", AutomationError("connection closed"), "Playing"], rounds=2)
                away = [row["round"] for row in report["turns"] if row["app"] == "port" and row["showing"].get("game_state") != "Playing"]
                self.assertTrue(away, "the scenario has turns outside the campaign")
                self.assertEqual(sorted(set(report["rounds_set_aside"])), sorted(set(away)))
                self.assertEqual(len(report["rounds_counted"]), 2, "another round was measured for each one set aside")
                self.assertEqual(report["scenes"]["port"]["measured_in"]["game_state"], "Playing")
                self.assertIn("the port was not in its running campaign when its frames were to be counted", report["table"])
                self.assertAlmostEqual(report["port"]["median_frame_ms"], 16.7, places=1, msg="no frame of a menu reached the numbers")

    def test_a_port_that_never_shows_its_campaign_is_an_error_not_a_table(self):
        with self.assertRaisesRegex(bench.ToolError, "not in its running campaign in any of its turns"):
            self.compare(TwoGamesDevice(), ["Menu"], rounds=2)

    def test_the_port_is_put_back_into_play_before_each_of_its_turns(self):
        device = TwoGamesDevice()

        class Channel:
            def __init__(self, *_):
                pass

            def enable(self):
                device.calls.append(("channel", "on"))

            def disable(self):
                device.calls.append(("channel", "off"))

        def play(target, game, **_):
            device.calls.append(("play", device.front))
            return {"game_state": "Playing", "day": 1, "night": False, "menu_closed": True}

        def capture(target, package, seconds, memory=None):
            device.calls.append(("frames", package))
            memory.append(800.0)
            return [16.7] * 300, "surface", 16.67

        class NoSampler:
            def __init__(self, *_, **__):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch("k2c.devicetest.Game", Channel), \
                mock.patch.object(bench, "prepare_port_campaign", return_value={"steps": ["continued the saved campaign"], "day": 1}), \
                mock.patch.object(bench, "back_into_play", side_effect=play), \
                mock.patch.object(bench, "capture_frames", side_effect=capture), \
                mock.patch.object(bench, "into_campaign_by_touch", return_value={"taps": 0, "looks": 0, "in_campaign": True}), \
                mock.patch.object(bench, "wait_until_it_draws", return_value=True), \
                mock.patch.object(bench.time, "sleep", lambda seconds: None), \
                mock.patch("k2c.hostload.Sampler", NoSampler):
            report = bench.run_comparison(device, Path(folder.name), rounds=2, say=lambda *_: None)
        port_turns = [i for i, call in enumerate(device.calls) if call == ("frames", device.port)]
        for index in port_turns:
            self.assertEqual(device.calls[index - 1], ("play", device.port), "out of the pause menu, then the frames")
        official_turns = [i for i, call in enumerate(device.calls) if call == ("frames", device.official)]
        for index in official_turns:
            self.assertNotEqual(device.calls[index - 1][0], "play", "the official game is only ever watched")
        self.assertIn("port measured in: Playing, day 1; before 2 of its 2 turns its pause menu was closed", report["table"])
        self.assertEqual(report["scenes"]["port"]["measured_in"], {"game_state": "Playing", "day": 1})
        self.assertEqual(device.calls[-3:], [("channel", "off"), ("stop", device.official), ("stop", device.port)])


class PortBackIntoPlay(unittest.TestCase):
    """The port comes back from behind another app showing its pause menu; the official game does not."""

    class Port:
        def __init__(self, states):
            self.states, self.asked, self.closed = list(states), 0, 0

        def attach(self, timeout=60.0):
            return self

        def state(self):
            self.asked += 1
            return {"game_state": self.states[min(self.asked - 1, len(self.states) - 1)], "day": 2, "night": False}

        def close(self):
            self.closed += 1

    def back(self, states):
        device, port = TwoGamesDevice(), self.Port(states)
        keys = []
        device.shell = lambda command, **_: keys.append(command) or ""
        with mock.patch.object(bench.time, "sleep", lambda seconds: None):
            shown = bench.back_into_play(device, port, timeout=5)
        return shown, keys, port

    def test_a_pause_menu_is_closed_with_the_back_key(self):
        shown, keys, port = self.back(["Menu", "Menu", "Playing"])
        self.assertEqual(keys, ["input keyevent KEYCODE_BACK"])
        self.assertEqual(shown, {"game_state": "Playing", "day": 2, "night": False, "menu_closed": True})
        self.assertEqual(port.closed, 1, "the channel is left alone again before frames are counted")

    def test_a_game_already_in_play_gets_no_key(self):
        shown, keys, _ = self.back(["Playing"])
        self.assertEqual((keys, shown["menu_closed"], shown["game_state"]), ([], False, "Playing"))

    def test_a_menu_that_stays_is_reported_as_such(self):
        clock = [0.0]
        device, port = TwoGamesDevice(), self.Port(["Menu"])
        device.shell = lambda command, **_: ""
        with mock.patch.object(bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                mock.patch.object(bench.time, "monotonic", lambda: clock[0]):
            shown = bench.back_into_play(device, port, timeout=5)
        self.assertEqual((shown["game_state"], shown["menu_closed"]), ("Menu", True))


class DrawsAgain(unittest.TestCase):
    def wait(self, frames_per_look, timeout=10.0):
        clock, looks = [0.0], iter(frames_per_look)
        with mock.patch.object(bench, "find_surface", lambda device, package: "surface"), \
                mock.patch.object(bench, "_latency", lambda device, surface: (16.67, list(range(1, next(looks) + 1)))), \
                mock.patch.object(bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                mock.patch.object(bench.time, "monotonic", lambda: clock[0]):
            return bench.wait_until_it_draws(mock.Mock(), "p", timeout=timeout), clock[0]

    def test_a_game_that_draws_is_not_kept_waiting(self):
        self.assertEqual(self.wait([120]), (True, 2.0))

    def test_a_game_still_coming_back_is_waited_for(self):
        drawing, waited = self.wait([0, 3, 0, 60])
        self.assertEqual((drawing, waited), (True, 8.0))

    def test_a_game_that_never_draws_ends_the_wait(self):
        drawing, waited = self.wait([0] * 50, timeout=10.0)
        self.assertEqual(drawing, False)
        self.assertGreaterEqual(waited, 10.0)


class TheSameKindOfCode(unittest.TestCase):
    """An x86_64 emulator translates the official game's arm64 code; the port's x86_64 build
    beside it is not a like-for-like comparison, and the report has to say so."""

    def compared(self, device) -> dict:
        helper = InTurns("test_who_goes_first_changes_every_round")
        self.addCleanup(helper.doCleanups)
        return helper.compare(device)[0]

    def test_the_same_code_needs_no_note(self):
        self.assertIsNone(bench.code_note("arm64-v8a", "arm64-v8a", ["arm64-v8a"]))
        self.assertIsNone(bench.code_note("arm64-v8a", "arm64-v8a", ["x86_64", "arm64-v8a"]))

    def test_unknown_code_is_not_guessed_at(self):
        self.assertIsNone(bench.code_note(None, "arm64-v8a", ["x86_64", "arm64-v8a"]))
        self.assertIsNone(bench.code_note("x86_64", None, []))

    def test_a_translated_official_game_is_named(self):
        note = bench.code_note("x86_64", "arm64-v8a", ["x86_64", "arm64-v8a"])
        self.assertIn("the port x86_64, the official game arm64-v8a", note)
        self.assertIn("translates the official game (arm64-v8a) as it runs", note)
        self.assertIn("not a like-for-like comparison", note)
        self.assertIn("the port's build for arm64-v8a", note)

    def test_the_report_carries_the_note(self):
        device = TwoGamesDevice()
        device.describe = lambda: {"model": "m", "serial": device.serial, "emulator": True, "refresh_hz": 60.0,
                                   "abis": ["x86_64", "arm64-v8a"]}
        device.installed = lambda package: {"version_name": "1",
                                            "abi": "arm64-v8a" if package == device.official else "x86_64"}
        report = self.compared(device)
        self.assertEqual(report["code"], {"official": "arm64-v8a", "port": "x86_64"})
        self.assertFalse(report["like_for_like"])
        self.assertIn("NOTE: the two games ran different machine code", report["table"])

    def test_a_like_for_like_run_says_nothing(self):
        device = TwoGamesDevice()
        device.installed = lambda package: {"version_name": "1", "abi": "arm64-v8a"}
        report = self.compared(device)
        self.assertTrue(report["like_for_like"])
        self.assertNotIn("different machine code", report["table"])


if __name__ == "__main__":
    unittest.main()
