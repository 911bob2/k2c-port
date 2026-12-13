# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser build in Chrome on an Android device or emulator: boot, a new campaign, riding and
paying by touch, a night, sound, a save that survives a reload.

The device is the one ``K2C_DEVICE`` names. The page is served from this machine and reached
from the device through ``adb reverse`` (``k2c.webrun.launch_android``), so it runs on
``http://127.0.0.1:<port>`` there, as a phone would run it with ``python -m k2c web
serve``. Chrome on the device is driven over DevTools through ``adb forward``.

Riding and paying are touch: DevTools touch events (``Input.dispatchTouchEvent``) that Chrome on the
device delivers to the page as a finger's, run through the Android touch driver's own steps
(``k2c.touch.Smoke``: a held drag rides, a drag down pays), judged by the purse and the position
the automation channel reports. The long parts (a night at twenty times speed, the save) use the
automation channel, as the desktop test does. The page is put into full screen through its own menu
by touch first, which turns a phone held upright to landscape, as a player would.

One run takes the device through the sequence once; the test methods look at what was recorded.
A report goes to ``work/reports/web-android.json`` (device, Chrome, renderer, seconds to boot,
frame times, memory, Chrome processes that died). Every test skips, quickly, when ``K2C_DEVICE``
is unset, names a device that is not connected, or the device has no Chrome; and, after a minute,
when Chrome there still shows its first-run screens (a person goes through them once).

    K2C_DEVICE=emulator-5554 python -m k2c test web-android
"""
import json
import os
import statistics
import time
import unittest
from pathlib import Path

from tests.integration import web_support as web

SERIAL = os.environ.get("K2C_DEVICE") or None
REPORT = web.ROOT / "work" / "reports" / "web-android.json"
MOVED = 1.0                     # world units a held drag must move the monarch


def _adb() -> Path | None:
    from k2c.androidsdk import AndroidSdk, ToolError
    try:
        return AndroidSdk.locate().adb
    except (ToolError, OSError):
        return None


def problem(adb: Path | None) -> str | None:
    """Why this cannot run here, or None."""
    if not web.RUN:
        return web.SKIP_REASON.replace("`python -m k2c test web`", "`python -m k2c test web-android`")
    from k2c import webrun
    found = webrun.android_chrome_problem(adb, SERIAL)
    if found:
        return found
    if not (web.build_root() / "k2c-build.json").is_file():
        return f"no browser build in {web.build_root()} (python -m k2c build --target web)"
    return None


def site_port() -> int:
    return int(web.site().rstrip("/").rsplit(":", 1)[1])


class SlowFinger(web.WebTouch):
    """``web_support.WebTouch`` with a finger that moves the way a hand does, over many frames: it
    rests a moment where it landed, then slides over half a second. The page on the emulator can
    draw fewer than ten frames a second and stall for a second while a busy PC holds it up; a drag
    whose whole slide falls between two frames reaches the game as a finger that never moved."""

    REST = 0.4
    SLIDE = 0.5

    def drag_hold_px(self, x1: int, y1: int, x2: int, y2: int, hold_ms: int = 1500, moves: int = 12) -> None:
        start, end = self.css(x1, y1), self.css(x2, y2)
        self.page.touch("start", [start])
        try:
            time.sleep(self.REST)
            for step in range(1, moves + 1):
                time.sleep(self.SLIDE / moves)
                t = step / moves
                self.page.touch("move", [(start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t)])
            time.sleep(hold_ms / 1000)
        finally:
            self.page.touch("end", [])


def start_campaign(game, wait: float = 900.0) -> dict:
    """``new_game``, waited out on a slow device: the game gives up on the command after its own
    180 s while the level is still being built, and the page can be too busy building it to answer
    for half a minute; the campaign starts anyway, so the state is watched until it is ``Playing``."""
    from k2c.automation import AutomationError
    try:
        return game.new_game(timeout=600)
    except AutomationError as error:
        if "did not start within" not in str(error) and "no reply" not in str(error):
            raise
    deadline = time.monotonic() + wait
    state: dict = {}
    while time.monotonic() < deadline:
        try:
            state = game.request("state", timeout=60)
        except AutomationError as error:
            if "no reply" not in str(error):
                raise
            continue
        if state.get("game_state") == "Playing":
            return state
        time.sleep(2)
    raise AssertionError(f"the campaign did not start within {wait:.0f} s after new_game gave up ({state})")


def webgl_facts(instance) -> dict:
    """WebGL 2 present, renderer and version strings, from a canvas of its own."""
    return instance.evaluate("""(() => {
        const gl = document.createElement('canvas').getContext('webgl2');
        if (!gl) return {webgl2: false};
        const info = gl.getExtension('WEBGL_debug_renderer_info');
        const out = {webgl2: true, version: gl.getParameter(gl.VERSION),
                     renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
                     vendor: info ? gl.getParameter(info.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
                     max_texture_size: gl.getParameter(gl.MAX_TEXTURE_SIZE)};
        const lose = gl.getExtension('WEBGL_lose_context');
        if (lose) lose.loseContext();
        return out;
    })()""")


class ChromeOnAndroid(unittest.TestCase):
    skip_reason = None
    instance = None

    @classmethod
    def setUpClass(cls):
        adb = _adb()
        cls.skip_reason = problem(adb)
        if cls.skip_reason:
            return
        from k2c import touch, webbench, webrun
        cls.r = r = {"serial": SERIAL}
        cls.steps = {}
        started = time.monotonic()
        clock = ""
        try:
            r["device"] = webbench.device_facts(adb, SERIAL)
            r["chrome_package"] = webrun.android_chrome_version(adb, SERIAL)
            clock = webrun.android_clock(adb, SERIAL)
            cls.instance = instance = webrun.launch_android(site_port(), "web-android", adb, SERIAL,
                                                            settings={"K2C_PLAYER_NAME": "Andi"}, timeout=300)
            instance.page.call("Inspector.enable")     # a crash of the tab's renderer arrives as Inspector.targetCrashed
            r["chrome"] = instance.browser.version().get("Browser")
            r["user_agent"] = instance.evaluate("navigator.userAgent")
            r["loaded"] = instance.wait_state("running", timeout=900)
            r["seconds_to_running"] = round(r["loaded"]["marks"]["running"] / 1000, 1)
            r["webgl"] = webgl_facts(instance)
            game = instance.client(timeout=300)
            r["boot"] = game.events[0]
            r["boot_line"] = web.boot_line(instance)
            log = instance.game_log()
            r["device_line"] = (lambda m: m.string if m else None)(log.wait(r"\[k2c-web\] device: ", 60))
            r["touch_line"] = (lambda m: m.string if m else None)(log.wait(r"touch: .*touch paths", 60))
            r["landscape"] = webrun.landscape_by_touch(instance)
            r["memory_first_screen"] = webbench.parse_meminfo(webrun.android_meminfo(adb, SERIAL))
            r["numbers_first_screen"] = instance.numbers()
            r["initial"] = game.state()
            r["new_game"] = start_campaign(game)
            game.rulers_invulnerable(True)
            r["purse"] = web.ensure_coins(game, 8)
            # Riding and paying by touch, through the Android touch driver's steps.
            r["geometry"] = instance.canvas_geometry()
            finger = SlowFinger(instance.page, r["geometry"])
            smoke = touch.Smoke(None, client=game, log=log, touch=finger)
            if smoke.run_step("game_loaded_with_touch", smoke.game_loaded):
                finger.scale = web.touch_scale(log.lines)
                r["scale"] = finger.scale
                smoke.run_step("game_playing", smoke.game)
                time.sleep(2.0)
                inner, outer = smoke.info["inner"], smoke.info["outer"]
                r["ride_before"] = game.request("player")
                smoke.run_step("ride_right", lambda s: smoke.drag(s, (inner + outer) / 2, 2500, False))
                time.sleep(0.5)
                r["ride_after"] = game.request("player")
                mark = log.mark()
                r["pay_before"] = web.player_coins(game)
                samples = []

                def pay(step):
                    import threading
                    stop = threading.Event()

                    def watch():
                        while not stop.is_set():
                            samples.append(web.player_coins(game))
                            time.sleep(0.2)
                    watcher = threading.Thread(target=watch, daemon=True)
                    watcher.start()
                    try:
                        smoke.pay(step)
                    finally:
                        stop.set()
                        watcher.join(5)
                smoke.run_step("pay", pay)
                r["pay_samples"] = samples
                r["pay_handler"] = touch.handler_samples(log.poll()[mark:])
                r["pay_after"] = web.player_coins(game)
            cls.steps = {step.name: step for step in smoke.steps}
            # The engine's note that the page's audio context runs (Chrome lets it start after a gesture).
            r["audio_context"] = next((line for line in instance.read_log().splitlines()
                                       if "Audio context resumed" in line), None)
            # A night: thirty in-game hours at twenty times speed, in two-hour steps.
            game.timescale(20)
            r["day_before"] = game.state()["day"]
            r["night_samples"] = []
            for _ in range(15):
                step = game.skip_time(2)
                r["night_samples"].append((step["day"], step["night"]))
            game.timescale(1)
            r["after_night"] = game.state()
            r["frames"] = instance.frames(10)
            r["memory_in_game"] = webbench.parse_meminfo(webrun.android_meminfo(adb, SERIAL))
            stored_before = instance.storage()["done"]
            r["at_save"] = game.state()
            r["saved"] = game.save(timeout=90)
            r["stored"] = instance.wait_stored(after=stored_before, timeout=90)
            r["before_reload"] = instance.numbers()
            r["listed"] = instance.saves_list()
            r["log_first_run"] = instance.read_log()[-3000:]
            r["fatal_first_run"] = instance.fatal_lines()
            # The save survives a reload of the page: the engine starts from nothing in the same tab.
            instance.reload(timeout=300)
            instance.wait_state("running", timeout=900)
            game = instance.client(timeout=300)
            r["continued"] = game.request("continue_game", timeout=900)
            r["after_reload"] = game.state()
            r["fatal_second_run"] = instance.fatal_lines()
            r["chrome_processes_died"] = webrun.android_chrome_deaths(adb, SERIAL, clock)
            r["tab_crashed"] = [event.get("params") for event in instance.page.events("Inspector.targetCrashed")]
            r["page_alive"] = instance.running() and instance.state() == "running"
        except webrun.ChromeFirstRun as error:
            # A device whose Chrome was never opened: a need of the suite, like Chrome itself.
            cls.skip_reason = str(error)
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"
            if cls.instance is not None:
                r["tab_crashed"] = [event.get("params") for event in cls.instance.page.events("Inspector.targetCrashed")]
            try:
                r["chrome_processes_died"] = webrun.android_chrome_deaths(adb, SERIAL, clock)
            except Exception:
                pass
        finally:
            r["seconds"] = round(time.monotonic() - started, 1)
            cls._write_report()

    @classmethod
    def _write_report(cls):
        r = cls.r
        frames = r.get("frames") or []
        heap = (r.get("before_reload") or r.get("numbers_first_screen") or {}).get("heap_bytes")
        report = {
            "serial": SERIAL, "device": r.get("device"), "chrome": r.get("chrome"),
            "chrome_package_version": r.get("chrome_package"), "user_agent": r.get("user_agent"),
            "webgl": r.get("webgl"), "renderer_seen_by_the_page": (r.get("loaded") or {}).get("gpu"),
            "seconds_to_running": r.get("seconds_to_running"), "load_marks_ms": (r.get("loaded") or {}).get("marks"),
            "days": {"new_campaign": (r.get("new_game") or {}).get("day"), "before_night": r.get("day_before"),
                     "after_night": (r.get("after_night") or {}).get("day"), "at_save": (r.get("at_save") or {}).get("day"),
                     "continued": (r.get("continued") or {}).get("day"),
                     "after_reload": (r.get("after_reload") or {}).get("day")},
            "night_samples": r.get("night_samples"),
            "frames": {"count": len(frames), "seconds": 10,
                       "median_ms": round(statistics.median(frames), 2) if frames else None},
            "memory": {"wasm_heap_mib": round(heap / 2**20, 1) if heap else None,
                       "first_screen": r.get("memory_first_screen"), "in_game": r.get("memory_in_game")},
            "canvas": (r.get("before_reload") or {}).get("canvas"),
            "pixel_ratio": (r.get("before_reload") or {}).get("pixel_ratio"),
            "landscape": r.get("landscape"), "audio": (r.get("before_reload") or {}).get("audio"),
            "audio_context": r.get("audio_context"),
            "touch_steps": {name: {"ok": step.ok, "detail": step.detail} for name, step in cls.steps.items()},
            "chrome_processes_died": r.get("chrome_processes_died"), "tab_crashed": r.get("tab_crashed"),
            "scenario_error": r.get("scenario_error"),
            "seconds": r.get("seconds"),
        }
        if (r.get("device") or {}).get("emulator"):
            report["note"] = ("an emulator stands in for a phone here: real Chrome for Android, but this PC's CPU and "
                              "GPU behind the emulator; its numbers are not an acceptance result")
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        if cls.instance is not None:
            cls.instance.kill()
            cls.instance = None

    def setUp(self):
        if self.skip_reason:
            self.skipTest(self.skip_reason)

    def result(self, key):
        if key not in self.r:
            self.fail(f"the run did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def step(self, name: str):
        if name not in self.steps:
            self.fail(f"touch step '{name}' did not run: {self.r.get('scenario_error')}; ran {list(self.steps)}")
        step = self.steps[name]
        self.assertTrue(step.ok, f"{name}: {step.detail}\n" + "\n".join(map(str, step.evidence[-12:])))
        return step

    def test_the_game_boots_in_chrome_on_the_device(self):
        self.assertIn("Android", self.result("user_agent"))
        self.assertTrue(self.result("webgl")["webgl2"], "no WebGL 2 in Chrome on the device")
        marks = self.result("loaded")["marks"]
        for name in ("code", "pack", "downloaded", "play", "runtime", "running"):
            self.assertIn(name, marks)
        boot = self.result("boot")
        self.assertEqual(boot["event"], "boot")
        self.assertEqual(boot["platform"], "WebGLPlayer")
        self.assertIn("[k2c-web] boot", self.result("boot_line"))
        print(f"\n  {self.r['chrome']} on {self.r['device'].get('model')} (Android {self.r['device'].get('android')}): "
              f"running {self.r['seconds_to_running']} s after the page load; renderer {self.r['webgl'].get('renderer')}")

    def test_the_page_takes_the_phone_paths(self):
        self.assertIsNotNone(self.result("device_line"), "no '[k2c-web] device:' line")
        self.assertIn("phone", self.result("device_line"))
        self.assertIn("touch paths on", self.result("touch_line") or "", "the touch paths did not come on")
        landscape = self.result("landscape")
        self.assertGreater(landscape["after"]["width"], landscape["after"]["height"],
                           f"the page is not in landscape after full screen by touch: {landscape}")

    def test_a_new_campaign_starts(self):
        self.assertFalse(self.result("initial")["game_running"])
        self.assertEqual(self.result("new_game")["program_state"], "RunningGame")
        self.assertEqual(self.result("new_game")["game_state"], "Playing")
        self.assertEqual(self.result("new_game")["day"], 1)
        self.step("game_loaded_with_touch")
        self.step("game_playing")

    def test_a_held_drag_rides(self):
        self.step("ride_right")
        before, after = self.result("ride_before"), self.result("ride_after")
        self.assertGreater(after["x"] - before["x"], MOVED, f"x {before['x']} -> {after['x']}")
        print(f"\n  touch drag rides: x {before['x']:.2f} -> {after['x']:.2f}")

    def test_a_drag_down_pays(self):
        self.step("pay")
        before = self.result("pay_before")
        lowest = min([before, *self.result("pay_samples"),
                      *[s["coins"] for s in self.result("pay_handler") if s["coins"] is not None]])
        self.assertLess(lowest, before, f"no coin left the purse: {before} -> {self.result('pay_samples')}")
        print(f"\n  touch drag down pays: purse {before} -> {lowest}")

    def test_a_night_passes(self):
        samples = self.result("night_samples")
        self.assertIn(True, [night for _, night in samples], f"no night in {samples}")
        self.assertGreater(self.result("after_night")["day"], self.result("day_before"), f"no new day: {samples}")

    def test_frames_keep_coming(self):
        frames = self.result("frames")
        self.assertGreater(len(frames), 50, "at least 5 frames a second over ten seconds")
        print(f"\n  {len(frames)} frames in 10 s, median {statistics.median(frames):.1f} ms")

    def test_sound_is_loaded_from_clip_files(self):
        audio = self.result("before_reload")["audio"]
        self.assertIsNotNone(audio, "the sound loader was never called")
        self.assertGreater(audio["decoded"] + audio["streamed"], 0)
        self.assertEqual(audio["failed"], 0)
        self.assertEqual(audio["plain"], 0, "every clip of the data points at a file")

    def test_the_save_survives_a_reload(self):
        self.assertTrue(self.result("saved")["written"])
        self.assertIsNone(self.result("stored")["error"])
        self.assertIn("global-v35", [item["name"] for item in self.result("listed")])
        self.assertEqual(self.result("continued")["program_state"], "RunningGame")
        # The day the save was made in comes back (the night is over by then: test_a_night_passes).
        self.assertGreater(self.result("at_save")["day"], self.result("day_before"))
        self.assertEqual(self.result("continued")["day"], self.result("at_save")["day"])
        self.assertEqual(self.result("after_reload")["day"], self.result("at_save")["day"])

    def test_nothing_broke_and_the_tab_survived(self):
        self.assertEqual(self.result("fatal_first_run"), [])
        self.assertEqual(self.result("fatal_second_run"), [])
        self.assertEqual(self.result("after_night")["exceptions_logged"], 0, self.r.get("log_first_run"))
        self.assertEqual(self.result("after_reload")["exceptions_logged"], 0)
        self.assertTrue(self.result("page_alive"), "the page is no longer running")
        self.assertEqual(self.result("tab_crashed"), [], "the tab's renderer crashed (Inspector.targetCrashed)")
        self.assertEqual(self.result("chrome_processes_died"), [], "Chrome processes died during the run")


if __name__ == "__main__":
    unittest.main()
