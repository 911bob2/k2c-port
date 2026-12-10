# SPDX-License-Identifier: AGPL-3.0-or-later
"""The soak loop of k2c/devicetest.py with a made-up game and device."""
import unittest
from unittest import mock

from k2c import devicetest
from k2c.androidsdk import ToolError
from k2c.automation import AutomationError


class FakeGameClient:
    """Answers like the game; the requests named in ``silent`` (by their running number) get no answer."""

    def __init__(self, silent=(), closed_at=None):
        self.silent, self.closed_at, self.count, self.asked = set(silent), closed_at, 0, []
        self.x = 0.0

    def request(self, command, **parameters):
        self.count += 1
        self.asked.append(command)
        if self.closed_at is not None and self.count >= self.closed_at:
            raise AutomationError("connection closed")
        if self.count in self.silent:
            raise AutomationError(f"no reply to '{command}' within 30s")
        if command == "state":
            return {"game_state": "Playing", "day": 3, "exceptions_logged": 0, "errors_logged": 0}
        if command == "player":
            self.x += 5.0
            return {"player": True, "x": self.x}
        return {"ok": True}

    def state(self):
        return self.request("state")

    def timescale(self, value):
        return self.request("timescale", value=value)


class FakeDevice:
    def pid(self, package):
        return 4242

    def memory_kb(self, package):
        return {"total_pss": 700 * 1024}

    def refresh_rate(self):
        return 60.0


class FakeGame:
    package = "org.k2c.port"


def soak(client, minutes=0.02):
    with mock.patch("k2c.bench.capture_frames", side_effect=ToolError("no surface in a unit test")), \
            mock.patch.object(devicetest.time, "sleep", lambda seconds: None):
        return devicetest._soak(FakeDevice(), FakeGame(), client, minutes, lambda *_: None)


class SoakLoop(unittest.TestCase):
    def test_a_game_that_always_answers(self):
        result = soak(FakeGameClient())
        self.assertEqual((result["unanswered"], result["longest_silence_s"]), (0, 0.0))
        self.assertGreaterEqual(result["samples"], 1)
        self.assertEqual(result["pids"], [4242])

    def test_one_unanswered_request_is_counted_and_the_soak_goes_on(self):
        # Requests: timescale, rulers_invulnerable, state, player, then per round input, state, player.
        client = FakeGameClient(silent={6})
        result = soak(client)
        self.assertEqual(result["unanswered"], 1)
        self.assertGreaterEqual(result["longest_silence_s"], 30)
        self.assertGreater(client.count, 7, "the soak stopped at the first unanswered request")
        self.assertEqual(result["day_end"], 3)

    def test_a_game_that_stays_silent_ends_the_run(self):
        client = FakeGameClient(silent=set(range(5, 100000)))
        with mock.patch.object(devicetest, "MAX_SILENCE_SECONDS", 0.05):
            with self.assertRaisesRegex(AutomationError, "has not answered"):
                soak(client, minutes=5)

    def test_a_closed_connection_is_not_mistaken_for_a_slow_answer(self):
        with self.assertRaisesRegex(AutomationError, "connection closed"):
            soak(FakeGameClient(closed_at=6))


def look(median=16.7, fps=59.0, low=40.0, busy=False, at="2026-01-01T10:02:00") -> dict:
    return {"median_frame_ms": median, "mean_fps": fps, "low_1pct_fps": low, "locked_to_refresh": False,
            "refresh_hz": 60.0, "from": at, "to": at,
            "host_pressure": ["the PC's graphics card was 90 % busy with SomeGame.exe: the emulator draws on the "
                              "same card and its frames wait"] if busy else []}


class SoakLooksAtTheFramesSeveralTimes(unittest.TestCase):
    def frames_soak(self, minutes, clock):
        """A soak whose clock is ``clock`` (a list of one value, advanced by every sleep and capture)."""
        def capture(device, package, seconds, memory=None):
            clock[0] += seconds
            return [16.7] * 600, "surface", 16.7

        with mock.patch("k2c.bench.capture_frames", side_effect=capture), \
                mock.patch.object(devicetest.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(devicetest.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + max(seconds, 0.01))):
            return devicetest._soak(FakeDevice(), FakeGame(), FakeGameClient(), minutes, lambda *_: None)

    def test_thirty_minutes_give_five_looks(self):
        result = self.frames_soak(30, [1000.0])
        self.assertEqual(len(result["frame_looks"]), 5)
        self.assertIs(result["frames"], result["frame_looks"][0])
        self.assertEqual(result["frames"]["refresh_hz"], 60.0)
        self.assertIn("from", result["frames"])
        self.assertGreaterEqual(result["samples"], 60, "the looks must leave the soak its samples")

    def test_a_short_soak_still_gets_one(self):
        self.assertEqual(len(self.frames_soak(1, [1000.0])["frame_looks"]), 1)

    def test_no_surface_is_not_an_error(self):
        result = soak(FakeGameClient())
        self.assertEqual((result["frames"], result["frame_looks"]), (None, []))


class PacingVerdict(unittest.TestCase):
    def test_every_look_on_time(self):
        ok, detail = devicetest.pacing_verdict([look(), look(at="2026-01-01T10:08:00")])
        self.assertTrue(ok)
        self.assertIn("2 of 2 looks on time", detail)
        self.assertIn("10:08 median 16.7 ms", detail)

    def test_a_late_look_with_nothing_pressing_on_the_device_fails(self):
        ok, detail = devicetest.pacing_verdict([look(), look(median=22.1, fps=36.0, low=5.9)])
        self.assertFalse(ok)
        self.assertIn("1 of 2 looks on time", detail)

    def test_a_good_average_rate_makes_up_for_a_median_between_two_refreshes(self):
        self.assertTrue(devicetest.pacing_verdict([look(median=18.6, fps=57.0)])[0])

    def test_a_late_look_while_the_pc_was_busy_is_set_aside(self):
        ok, detail = devicetest.pacing_verdict([look(), look(median=22.1, fps=36.0, busy=True), look()])
        self.assertTrue(ok)
        self.assertIn("2 of 2 looks on time, 1 more set aside (PC busy)", detail)
        self.assertIn("36.0 fps, 1% low 40.0 fps (PC busy)", detail)

    def test_on_time_although_the_pc_was_busy_every_time(self):
        ok, detail = devicetest.pacing_verdict([look(busy=True), look(median=30.0, fps=28.0, busy=True)])
        self.assertTrue(ok)
        self.assertIn("on time in 1 of 2 looks, all taken while the PC was busy", detail)

    def test_never_on_time_and_the_pc_busy_throughout_fails_and_says_why(self):
        ok, detail = devicetest.pacing_verdict([look(median=30.0, fps=28.0, busy=True)] * 3)
        self.assertFalse(ok)
        self.assertIn("says nothing about the game", detail)
        self.assertIn("graphics card was 90 % busy with SomeGame.exe", detail)

    def test_a_physical_device_has_no_looks_set_aside(self):
        # run() leaves host_pressure empty for anything but an emulator
        late = look(median=30.0, fps=28.0)
        self.assertFalse(devicetest.pacing_verdict([look(), late])[0])


class Summary(unittest.TestCase):
    def test_the_pc_during_the_soak_is_in_the_text_report(self):
        from k2c import hostload
        from tests.unit.test_hostload import sample
        busy = look(median=22.1, fps=36.0, busy=True)
        report = {"device": {"model": "m", "android": "16", "emulator": True}, "package": "org.k2c.port",
                  "installed": {"version_name": "0.1.0"}, "started": "t", "steps": [], "passed": True,
                  "soak": {"host": hostload.summary([sample(gpu_load=93.0)] * 4), "frame_looks": [look(), busy]}}
        text = devicetest.summary(report)
        self.assertIn("the PC during the soak: processor 40 % busy", text)
        self.assertIn("note: frames looked at from 10:02:00: the PC's graphics card was 90 % busy with SomeGame.exe", text)

    def test_foreign_dialogs_are_noted_in_the_text_report(self):
        report = {"device": {"model": "m", "android": "16", "emulator": True}, "package": "org.k2c.port",
                  "installed": {"version_name": "0.1.0"}, "started": "t", "steps": [{"name": "a", "ok": True, "detail": ""}],
                  "passed": True, "system_dialogs": ["com.android.systemui", "com.android.systemui"]}
        text = devicetest.summary(report)
        self.assertIn("com.android.systemui (2 time(s)); answered with Wait", text)
        self.assertTrue(text.endswith("RESULT: PASS"))


if __name__ == "__main__":
    unittest.main()
