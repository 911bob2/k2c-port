# SPDX-License-Identifier: AGPL-3.0-or-later
"""Touch helpers (k2c/touch.py) and the Android touch plan fragment, without a device."""
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from k2c import layout
from k2c import touch

ROOT = Path(__file__).resolve().parents[2]


class FakeDevice:
    serial = "fake-1"

    def __init__(self, wm="Physical size: 1080x2400\n"):
        self.wm = wm
        self.commands: list[str] = []

    def shell(self, command, timeout=120, check=False):
        self.commands.append(command)
        return self.wm if command == "wm size" else ""


class ScreenSize(unittest.TestCase):
    def test_portrait_panel_is_reported_in_landscape(self):
        self.assertEqual(touch.landscape("Physical size: 1080x2400\n"), (2400, 1080))

    def test_override_size_wins(self):
        self.assertEqual(touch.landscape("Physical size: 1440x3120\nOverride size: 1080x2340\n"), (2340, 1080))

    def test_garbage_is_an_error(self):
        with self.assertRaises(ValueError):
            touch.landscape("error: no display")


class Gestures(unittest.TestCase):
    def setUp(self):
        self.device = FakeDevice()
        self.touch = touch.Touch.of(self.device)

    def test_relative_points_are_clamped_to_the_screen(self):
        self.assertEqual(self.touch.px(0.5, 0.5), (1200, 540))
        self.assertEqual(self.touch.px(1.2, -0.1), (2399, 0))

    def test_input_commands(self):
        self.touch.tap(0.5, 0.5)
        self.touch.swipe(0.25, 0.5, 0.75, 0.5, 400)
        self.touch.hold(0.1, 0.1, 1500)
        self.touch.back()
        self.touch.tap_rect((100, 200, 50, 20))
        self.assertEqual(self.device.commands[1:], [
            "input tap 1200 540",
            "input swipe 600 540 1800 540 400",
            "input swipe 240 108 240 108 1500",
            "input keyevent KEYCODE_BACK",
            "input tap 125 210",
        ])

    def test_held_drag_uses_motion_events(self):
        self.touch.drag_hold_px(1000, 600, 1300, 600, hold_ms=2500, moves=3)
        self.assertEqual(self.device.commands[-1],
                         "input motionevent DOWN 1000 600; input motionevent MOVE 1100 600; "
                         "input motionevent MOVE 1200 600; input motionevent MOVE 1300 600; "
                         "sleep 2.5; input motionevent UP 1300 600")


LOG = [
    "touch: Android touch screen, touch paths on (screen 2400x1080, 420 dpi)",
    "touch target select 950 940 500 90 (BiomeSelect)",
    "touch target swipe 0 200 2400 600 (BiomeSelect)",
    "touch target select 960 930 480 95 (DifficultySelect)",
    "touch: in-game touch enabled, Rewired touch controller 'Touch' id 0, handler controller set, deadzone 42-126 px, "
    "menu corner 168 px, tap max 0.25 s, coop False",
    "touch: handler h=1 gallop=False pay=False ability=False touches=1 monarch x=10.50 coins=3 speed=Walking",
    "touch: handler h=1 gallop=True pay=False ability=False touches=1 monarch x=12.00 coins=3 speed=Galloping",
    "touch: handler h=0 gallop=False pay=True ability=False touches=1",
]


class LogParsing(unittest.TestCase):
    def test_latest_target_per_name(self):
        found = touch.targets(LOG)
        self.assertEqual(found["select"], (960, 930, 480, 95))
        self.assertEqual(found["swipe"], (0, 200, 2400, 600))

    def test_handler_samples(self):
        samples = touch.handler_samples(LOG)
        self.assertEqual(len(samples), 3)
        self.assertEqual(samples[1], {"h": 1.0, "gallop": True, "pay": False, "ability": False, "touches": 1,
                                      "x": 12.0, "coins": 3})
        self.assertIsNone(samples[2]["x"])
        self.assertTrue(samples[2]["pay"])

    def test_game_summary(self):
        match = touch.GAME_INFO.search(LOG[4])
        self.assertEqual(match.groups(), ("enabled", "42", "126", "168"))

    def test_game_log_keeps_trace_lines_and_waits(self):
        raw = ["I/Unity: [K2C] " + line for line in LOG[:2]] + ["noise"]
        calls = []

        def fetch():
            calls.append(1)
            return raw if len(calls) > 1 else raw[:1]

        log = touch.GameLog(fetch)
        match = log.wait(r"touch target select", timeout=5, interval=0)
        self.assertIsNotNone(match)
        self.assertEqual(log.lines, LOG[:2])
        self.assertIsNone(log.wait(r"never", timeout=0, interval=0))


UI_LOG = [
    "touch target ui.OnButtonContinue 900 300 600 80 (Continue Button)",
    "touch: 1 ui buttons reported",
    "touch: DLC promotion popup open",
    "touch target ui.OnButtonContinue 900 300 600 80 (Continue Button)",
    "touch target ui.Buy 700 800 300 90 (ButtonBuy)",
    "touch target ui.ButtonCancel 1196 228 166 166 (ButtonCancel)",
    "touch: 3 ui buttons reported",
    "touch: handler h=0 gallop=False pay=False ability=False touches=0",
]


class UiButtons(unittest.TestCase):
    def test_newest_report_only(self):
        index, buttons = touch.ui_buttons(UI_LOG)
        self.assertEqual(index, 6)
        self.assertEqual([b[0] for b in buttons], ["ui.OnButtonContinue", "ui.Buy", "ui.ButtonCancel"])
        self.assertEqual(buttons[2][1:], ((1196, 228, 166, 166), "ButtonCancel"))
        self.assertEqual(touch.ui_buttons(UI_LOG[2:4]), (-1, []))

    def test_pick_never_matches_the_buy_button_for_close(self):
        _, buttons = touch.ui_buttons(UI_LOG)
        self.assertEqual(touch.pick(buttons, r"cancel|close")[0], "ui.ButtonCancel")
        self.assertIsNone(touch.pick(buttons, r"skip"))


class LifecycleAndPanelLines(unittest.TestCase):
    def test_save_line(self):
        found = touch.SAVE_LINE.search("save on pause: written (51234 bytes in 84 ms), day 2 clock 9.50, "
                                       "monarch x=-61.25, /data/user/0/org.k2c.port/files/Release/global-v35")
        self.assertEqual(found.groups(), ("pause", "written", "51234 bytes in 84 ms", "2", "9.50", "-61.25"))
        skipped = touch.SAVE_LINE.search("save on pause: skipped (the game's own save is under way)")
        self.assertEqual(skipped.group(2), "skipped")
        self.assertIsNone(skipped.group(4))

    def test_join_code_in_the_read_only_field(self):
        line = 'touch target ui.IPInputField 900 400 600 80 (IPInputField field "K7M-P3Q" read-only)'
        self.assertEqual(touch.CODE_IN_FIELD.search(line).group(1), "K7M-P3Q")
        self.assertIsNone(touch.CODE_IN_FIELD.search('touch target ui.IPInputField 900 400 600 80 (IPInputField field "")'))

    def test_text_field_focus_line(self):
        line = ("touch: text field Input Field focused: soft keyboard not open (supported True, in-place editing True, "
                "keyboard type URL)")
        self.assertEqual(touch.TEXT_FIELD.search(line).groups(), ("Input Field", "not open", "True", "True"))
        self.assertIsNone(touch.TEXT_FIELD.search("touch: text field left (soft keyboard closed)"))
        controls = [("ui.OnToggleTutorial", (0, 0, 1, 1), 'Toggle on "SKIP TUTORIAL"'),
                    ("ui.OnContinueClick", (0, 0, 1, 1), 'Skip "SKIP"')]
        self.assertEqual(touch.pick(controls, r"skip|^ui\.OnContinueClick$")[0], "ui.OnContinueClick")

    def test_panel_runs_need_no_particular_last_step(self):
        device = FakeDevice()
        panel = touch.Panel(device, log=touch.GameLog(lambda: []), touch=touch.Touch(device, 2400, 1080), sleep=lambda s: None)
        panel.run_step("one", lambda step: setattr(step, "ok", True))
        self.assertTrue(panel.report()["ok"])


class ModPageRows(unittest.TestCase):
    """The Mod page reports only the rows it shows; a row further down is reached by its marker."""

    TOP = ["touch target ui.K2C_Mod_hud.coins 400 200 900 80 (Row)",
           "touch target ui.K2C_Mod_MoreBelow 1500 700 90 90 (K2C_Mod_MoreBelow)",
           "touch: 2 ui buttons reported"]
    END = ["touch target ui.K2C_Mod_debug.console 400 600 900 80 (Row)",
           "touch target ui.K2C_Mod_MoreAbove 1500 200 90 90 (K2C_Mod_MoreAbove)",
           "touch: 2 ui buttons reported"]

    def panel(self, pages):
        """A page that moves one of ``pages`` on with every tap on its lower marker."""
        device = FakeDevice()

        def fetch():
            taps = sum(1 for command in device.commands if command.startswith("input") and " tap 1545 745" in command)
            lines = []
            for page in pages[:taps + 1]:
                lines += page
            return [touch.TRACE + line for line in lines]
        return device, touch.Panel(device, log=touch.GameLog(fetch), touch=touch.Touch(device, 2400, 1080), sleep=lambda s: None)

    def test_a_row_that_is_shown_is_found_without_a_tap(self):
        device, panel = self.panel([self.TOP])
        step = touch.Step("row")
        self.assertEqual(panel.mod_row(step, "hud.coins", timeout=1)[0], "ui.K2C_Mod_hud.coins")
        self.assertFalse(any(" tap " in command for command in device.commands))

    def test_a_row_further_down_is_scrolled_to(self):
        device, panel = self.panel([self.TOP, self.END])
        step = touch.Step("row")
        found = panel.mod_row(step, "debug.console", timeout=1)
        self.assertEqual(found[0], "ui.K2C_Mod_debug.console")
        self.assertEqual(sum(1 for command in device.commands if " tap 1545 745" in command), 1)
        self.assertIn("tapped ui.K2C_Mod_MoreBelow to bring debug.console into view", step.evidence)

    def test_a_row_that_does_not_exist_is_none_and_the_end_is_not_tapped_past(self):
        device, panel = self.panel([self.TOP, self.END])
        self.assertIsNone(panel.mod_row(touch.Step("row"), "no.such", timeout=0.2))
        self.assertEqual(sum(1 for command in device.commands if " tap 1545 745" in command), 1)


class SmokeReport(unittest.TestCase):
    def test_a_failing_step_is_reported_not_raised(self):
        device = FakeDevice()
        smoke = touch.Smoke(device, log=touch.GameLog(lambda: []), touch=touch.Touch(device, 2400, 1080), sleep=lambda s: None)

        def broken(step):
            raise RuntimeError("adb went away")

        self.assertFalse(smoke.run_step("broken", broken))
        report = smoke.report()
        json.dumps(report)
        self.assertFalse(report["ok"])
        self.assertEqual(report["steps"][0]["name"], "broken")
        self.assertIn("adb went away", report["steps"][0]["detail"])


class CarouselDevice(FakeDevice):
    """A made-up game behind the device: a carousel of seven biomes that logs like the mod. The
    swipes whose running number is in ``missed`` fall into one long frame and are never seen;
    those in ``twice`` turn it two steps."""

    def __init__(self, biome=0, missed=(), twice=()):
        super().__init__()
        self.biome, self.missed, self.twice, self.swipes = biome, set(missed), set(twice), 0
        self.log = ["I Unity: [K2C] touch target swipe 0 0 2400 907 (BiomeSelect)"]

    def shell(self, command, timeout=120, check=False):
        found = re.fullmatch(r"input swipe (\d+) \d+ (\d+) \d+ (\d+)", command)
        if found:
            self.swipes += 1
            if self.swipes not in self.missed:
                side = "left" if int(found.group(2)) > int(found.group(1)) else "right"     # finger right: turns left
                for _ in range(2 if self.swipes in self.twice else 1):
                    self.biome = (self.biome + (1 if side == "right" else -1)) % 7
                    self.log.append(f"I Unity: [K2C] biome select: swipe (drag) turned BiomeSelect {side} -> biome {self.biome}, "
                                    "difficulty Normal, monarch Error")
        return super().shell(command, timeout, check)

    def smoke(self):
        return touch.Smoke(self, log=touch.GameLog(lambda: list(self.log)), touch=touch.Touch(self, 2400, 1080),
                           sleep=lambda seconds: None)


class CarouselSwipes(unittest.TestCase):
    def setUp(self):
        # The routine waits up to ten seconds for the game's line; here the game answers at once or never.
        clock = [0.0]
        patches = [mock.patch.object(touch.time, "monotonic", lambda: clock[0]),
                   mock.patch.object(touch.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def swipe(self, device, direction):
        smoke = device.smoke()
        smoke.run_step("swipe", lambda step: smoke.swipe(step, "BiomeSelect", direction))
        return smoke.steps[-1]

    def test_one_swipe_one_turn(self):
        device = CarouselDevice()
        step = self.swipe(device, "left")
        self.assertTrue(step.ok)
        self.assertEqual((device.swipes, device.biome, step.detail), (1, 1, ""))
        sent = [command for command in device.commands if command.startswith("input swipe")][0].split()
        travel = abs(int(sent[4]) - int(sent[2]))
        self.assertEqual(travel, 720, "one and a half steps of a carousel that turns every fifth of the screen")
        self.assertEqual(int(sent[6]), touch.SWIPE_MS)

    def test_a_swipe_the_game_never_noticed_is_made_again(self):
        device = CarouselDevice(missed={1})
        step = self.swipe(device, "left")
        self.assertTrue(step.ok)
        self.assertEqual((device.swipes, device.biome), (2, 1))
        self.assertEqual(step.detail, "swiped 2 times: swipe 1 not noticed by the game")

    def test_a_game_that_never_reacts_fails_the_step(self):
        device = CarouselDevice(missed={1, 2, 3})
        step = self.swipe(device, "right")
        self.assertFalse(step.ok)
        self.assertEqual(device.swipes, 3)
        self.assertIn("no 'carousel turned left' after 3 swipes", step.detail)

    def test_two_turns_from_one_swipe_fail_the_step(self):
        device = CarouselDevice(twice={1})
        step = self.swipe(device, "left")
        self.assertFalse(step.ok)
        self.assertEqual(step.detail, "one swipe turned the carousel 2 times")

    def back_to_first(self, device, turn_first=()):
        smoke = device.smoke()
        for direction in turn_first:
            smoke.run_step("swipe", lambda step: smoke.swipe(step, "BiomeSelect", direction))
        before = device.swipes
        smoke.run_step("first", smoke.first_biome_again)
        return smoke.steps[-1], device.swipes - before

    def test_a_carousel_that_never_turned_is_on_the_first_biome(self):
        step, swipes = self.back_to_first(CarouselDevice())
        self.assertEqual((step.ok, step.detail, swipes), (True, "the carousel never turned", 0))

    def test_back_on_the_first_biome_needs_no_swipe(self):
        step, swipes = self.back_to_first(CarouselDevice(), turn_first=("left", "right"))
        self.assertEqual((step.ok, step.detail, swipes), (True, "the carousel stands on biome 0", 0))

    def test_the_run_that_failed_a_lost_swipe_left_it_on_the_last_biome(self):
        # A recorded run: the first swipe fell into one long frame, the second one turned from the
        # first biome to the last; recovery follows the logged biome index, not a promotion popup.
        device = CarouselDevice(missed={1, 2, 3})
        step, swipes = self.back_to_first(device, turn_first=("left", "right"))
        self.assertEqual(device.biome, 0)
        self.assertEqual((step.ok, swipes), (True, 1))
        self.assertEqual(step.detail, "the carousel stands on biome 0 after 1 swipe(s) back")

    def test_the_shorter_way_round(self):
        device = CarouselDevice()
        step, swipes = self.back_to_first(device, turn_first=("left", "left", "left"))        # on biome 3
        self.assertEqual((step.ok, swipes, device.biome), (True, 3, 0))
        device = CarouselDevice()
        step, swipes = self.back_to_first(device, turn_first=("right", "right"))              # on biome 5
        self.assertEqual((step.ok, swipes, device.biome), (True, 2, 0))

    def test_a_carousel_that_cannot_be_turned_back_fails_the_step(self):
        device = CarouselDevice(missed=set(range(2, 40)))
        step, swipes = self.back_to_first(device, turn_first=("left",))
        self.assertFalse(step.ok)
        self.assertIn("the carousel stands on biome 1 after 6 swipe(s) back", step.detail)


def load_plan(path: Path) -> dict:
    """The patcher's plan format: JSON with // comments."""
    text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.strip().startswith("//"))
    return json.loads(text)


# static types whose hooked methods take no instance: the first parameter (or none) expected
STATIC_TYPES = {"Language": r"Rewired\.Player \w+", "PromoManager": r"\)"}


def check_fragment(case: unittest.TestCase, name: str) -> dict:
    """Every hook of a plan fragment exists in the mod's sources with the patcher's signature."""
    plan = load_plan(layout.MOD / "plan.d" / name)
    case.assertEqual(plan["mod_assembly"], "K2C.Mod.dll")
    sources = {path.name: path.read_text(encoding="utf-8") for path in (layout.MOD / "K2C.Mod").rglob("*.cs")}
    for patch in plan["patches"]:
        case.assertIn(patch["op"], ("prefix", "replace"))
        hook_type, method = patch["hook"].split("::")
        source = sources.get(hook_type.split(".")[-1] + ".cs", "")
        # hooks on instance methods take the instance first; static methods take their parameters
        first = STATIC_TYPES[patch["type"]] if patch["type"] in STATIC_TYPES else rf"{re.escape(patch['type'])} self"
        case.assertRegex(source, rf"public static (bool|void) {method}\({first}",
                         f"{patch['hook']} missing or with an unexpected signature")
        # prefixes return bool (true skips the original); replacements return what the original does
        expected = "bool" if patch["op"] == "prefix" or patch["method"].startswith("get_") else "void"
        case.assertRegex(source, rf"public static {expected} {method}\(")
    return plan


class AndroidPlanFragment(unittest.TestCase):
    def test_hooks_exist_in_the_mod_sources(self):
        check_fragment(self, "android.json")

    def test_every_touch_hook_checks_the_android_gate(self):
        source = (layout.MOD / "K2C.Mod" / "Android" / "TouchHooks.cs").read_text(encoding="utf-8")
        for match in re.finditer(r"public static \w+ ((?:BiomeSelect|ManualScrollRect|Language)_\w+)\([^)]*\)\s*\{(.*?)\n        \}", source, re.S):
            self.assertIn("TouchInput.Active", match.group(2), f"{match.group(1)} must do nothing off Android")

    def test_the_promotion_switch_keeps_its_answer_off_android(self):
        source = (layout.MOD / "K2C.Mod" / "Android" / "AndroidMenu.cs").read_text(encoding="utf-8")
        body = re.search(r"public static bool PromoManager_AreNonDlcAllowed\(\)\s*\{(.*?)\}", source, re.S).group(1)
        # true (the original answer) everywhere but Android and the browser (docs/port/patches.md, "Browser")
        self.assertIn("platform != RuntimePlatform.Android", body)
        self.assertIn("platform != RuntimePlatform.WebGLPlayer", body)
        self.assertNotIn("RuntimePlatform.OSXPlayer", body)


class OfflineMenuPlanFragment(unittest.TestCase):
    """port/mod/plan.d/offline-menu.json: no cloud-save login, no DLC promotion by itself, on every
    platform, through the game's own switches; the originals still run without mutating DLC services."""

    SOURCE = layout.MOD / "K2C.Mod" / "Hooks" / "OfflineMenuHooks.cs"

    def test_hooks_exist_in_the_mod_sources(self):
        plan = check_fragment(self, "offline-menu.json")
        self.assertEqual({(p["type"], p["method"], p["op"]) for p in plan["patches"]},
                         {("Menu", "UpdateMenuStatus", "prefix"), ("Game", "StartTime", "prefix")})

    def test_the_originals_still_run_on_every_platform(self):
        source = self.SOURCE.read_text(encoding="utf-8")
        for method in ("Menu_UpdateMenuStatus", "Game_StartTime"):
            body = re.search(rf"public static bool {method}\([^)]*\)\s*\{{(.*?)\n        \}}", source, re.S).group(1)
            self.assertIn("return false", body, f"{method} must let the original run")
            self.assertNotIn("return true", body, f"{method} must not skip the original")
            self.assertNotIn("Application.platform", body, f"{method} applies on every platform")

    def test_the_games_own_switches_and_no_dlc_service_mutation(self):
        source = self.SOURCE.read_text(encoding="utf-8")
        self.assertIn("self.CloudSavesEnabled = false", source)
        self.assertIn("LastSeenDLCPromptVersion = DlcPromptVersion", source)
        for forbidden in ("DlcService", "SetActive(", "Destroy("):
            self.assertNotIn(forbidden, source)


class ModSettingsHelpers(unittest.TestCase):
    def test_coin_line_adds_gems_only_when_carried(self):
        self.assertEqual(touch.hud_expected_coins({"coins": 12, "gems": 0}), "12")
        self.assertEqual(touch.hud_expected_coins({"coins": 3, "gems": 2}), "3 COINS  2 GEMS")

    def test_stamina_percent_is_read_from_the_second_line(self):
        self.assertEqual(touch.hud_percent("57% TIRED"), 57)
        self.assertEqual(touch.hud_percent("100%"), 100)
        self.assertIsNone(touch.hud_percent(""))

    def test_mod_rows_are_found_by_their_target_names(self):
        lines = ["touch target ui.K2C_Mod_hud.coins 100 200 300 40 (K2C_Mod_hud.coins on \"SHOW COIN COUNT\")",
                 "touch target ui.K2C_Mod_view.zoom_Right 500 300 30 30 (K2C_Mod_view.zoom_Right \">\")",
                 "touch target ui.HideOne 10 10 80 40 (Back \"BACK\")",
                 "touch: 3 ui buttons reported"]
        _, controls = touch.ui_buttons(lines)
        found = touch.pick(controls, r"^ui\.K2C_Mod_hud\.coins$")
        self.assertIsNotNone(found)
        self.assertIn(" on", found[2])
        self.assertIsNotNone(touch.pick(controls, r"^ui\.K2C_Mod_view\.zoom_Right$"))

    def test_size_entry_shows_while_a_number_is_on(self):
        self.assertFalse(touch.size_row_visible({"hud.coins": 0, "hud.stamina": 0}))
        self.assertTrue(touch.size_row_visible({"hud.coins": 1, "hud.stamina": 0}))
        self.assertTrue(touch.size_row_visible({"hud.coins": 0, "hud.stamina": 1}))

    def test_rectangles_touching_do_not_overlap(self):
        self.assertFalse(touch.rects_overlap([0, 0, 10, 10], [0, 10, 10, 10]))
        self.assertTrue(touch.rects_overlap([0, 0, 10, 10], [5, 9, 10, 10]))

    @staticmethod
    def _hud(index, text, pouch=(100, 200, 40, 40), units=(20, 10), pixel=2, screen=(1200, 1080), scale=None):
        return {"multiplier": index + 1, "pixel": pixel, "screen": list(screen),
                "text_scale": pixel * (index + 1) if scale is None else scale,
                "players": [{"drawn": True, "shown": "12\n50%", "text_rect": list(text), "pouch_rect": list(pouch),
                             "text_units": list(units), "view_rect": [0, 0, *screen]}]}

    def test_size_problems_none_for_a_good_set(self):
        sizes = [self._hud(0, (110, 178, 40, 20)), self._hud(1, (100, 158, 80, 40)), self._hud(2, (90, 138, 120, 60))]
        self.assertEqual(touch.hud_size_problems(sizes), [])

    def test_size_problems_none_when_capped_to_a_twelfth_of_the_view(self):
        # a 540 px view: two lines may take 45 px, so Large (6) draws at 4 like Medium
        sizes = [self._hud(0, (110, 178, 40, 20), screen=(1200, 540)), self._hud(1, (100, 158, 80, 40), screen=(1200, 540)),
                 self._hud(2, (100, 158, 80, 40), screen=(1200, 540), scale=4)]
        self.assertEqual(touch.hud_size_problems(sizes), [])

    def test_size_problems_found_too(self):
        self.assertTrue(touch.hud_size_problems([{"multiplier": 1, "pixel": 1, "screen": [10, 10],
                                                  "players": [{"drawn": False}]}]))

    def test_size_problems_found(self):
        sizes = [self._hud(0, (110, 178, 40, 20)), self._hud(1, (100, 210, 80, 40)), self._hud(2, (1150, 138, 120, 60))]
        problems = touch.hud_size_problems(sizes)
        self.assertTrue(any("over the pouch" in p for p in problems), problems)
        self.assertTrue(any("outside the player's view" in p for p in problems), problems)
        wrong_height = [self._hud(0, (110, 178, 40, 20)), self._hud(1, (100, 158, 80, 30)), self._hud(2, (90, 138, 120, 60))]
        self.assertTrue(any("expected 10 x 4" in p for p in touch.hud_size_problems(wrong_height)))
        too_tall = [self._hud(0, (110, 178, 40, 20), screen=(1200, 540)), self._hud(1, (100, 158, 80, 40), screen=(1200, 540)),
                    self._hud(2, (90, 138, 120, 60), screen=(1200, 540))]
        self.assertTrue(any("more than a twelfth" in p for p in touch.hud_size_problems(too_tall)))
        needless = [self._hud(0, (110, 178, 40, 20)), self._hud(1, (110, 178, 40, 20), scale=2), self._hud(2, (90, 138, 120, 60))]
        problems = touch.hud_size_problems(needless)
        self.assertTrue(any("capped at 2" in p for p in problems), problems)
        self.assertFalse(any("shrink" in p for p in problems), problems)


class DebugConsoleHelpers(unittest.TestCase):
    DUMP = [
        'button: K2C Cheats Button [shown] screen=(500,100)-(700,130) text="DEBUG CONSOLE" label_w=90 box_w=150 font=8 '
        'overflow=Wrap [RectTransform,CanvasRenderer,Image,Button]',
        '  sibling Continue: Continue [shown] screen=(500,300)-(700,330) text="RESUME GAME" label_w=80 box_w=150 font=8 '
        'overflow=Wrap [RectTransform,Button]',
        '  sibling Hidden: Hidden [hidden] screen=(500,100)-(700,130) text="X" label_w=5 box_w=150 font=8 overflow=Wrap []',
        'mark: K2C Cheated Mark [hidden] screen=(10,20)-(60,30) text="CHEATED" label_w=40 box_w=50 font=6 overflow=Overflow []',
        'panel: K2C Cheat Console [hidden] screen=(0,0)-(1200,540) [RectTransform,CanvasRenderer,Image,Canvas]',
        'field: none',
    ]

    def rows(self):
        return touch.console_dump_rows(self.DUMP)

    def test_dump_lines_are_read(self):
        rows = {row["label"]: row for row in self.rows()}
        self.assertEqual(rows["button"]["rect"], [500, 100, 700, 130])
        self.assertEqual((rows["button"]["text"], rows["button"]["label_w"], rows["button"]["font"]), ("DEBUG CONSOLE", 90, 8))
        self.assertFalse(rows["button"]["bestfit"])
        self.assertTrue(rows["sibling Continue"]["shown"])
        self.assertFalse(rows["sibling Hidden"]["shown"])
        self.assertNotIn("text", rows["panel"])
        self.assertNotIn("field", rows)  # "none": no object

    def test_fit_fields_after_the_links_are_read(self):
        line = ('run: K2C Run [shown] screen=(10,10)-(90,40) text="RUN" label_w=20 box_w=60 font=8 overflow=Overflow '
                'nav=Explicit up=K2C_Field down=K2C_Close want=(20,10) fits=yes label_offset_y=-0.5 [RectTransform,Button]')
        row = touch.console_dump_rows([line])[0]
        self.assertEqual((row["nav"], row["up"], row["down"]), ("Explicit", "K2C_Field", "K2C_Close"))
        self.assertEqual((row["fits"], row["want"], row["missing"], row["label_offset_y"]), ("yes", [20, 10], "", -0.5))
        lacking = line.replace("fits=yes", 'fits=no missing="|%"')
        self.assertEqual(touch.console_dump_rows([lacking])[0]["missing"], "|%")

    def test_a_good_button_has_no_problems(self):
        self.assertEqual(touch.console_button_problems(self.rows(), 1200, 540), [])

    def test_button_problems(self):
        dump = list(self.DUMP)
        dump[0] = ('button: K2C Cheats Button [shown] screen=(-50,310)-(650,560) text="DEBUG CONSOLE" label_w=190 '
                   'box_w=150 font=6 bestfit overflow=Wrap []')
        problems = " | ".join(touch.console_button_problems(touch.console_dump_rows(dump), 1200, 540))
        for what in ("outside the screen", "over Continue", "wide in a 150 box", "font 6", "best fit"):
            self.assertIn(what, problems)
        hidden = [self.DUMP[0].replace("[shown]", "[hidden]")]
        self.assertEqual(touch.console_button_problems(touch.console_dump_rows(hidden), 1200, 540),
                         ["the DEBUG CONSOLE button is not shown"])

    # The main page as a dump shows it (Unity screen pixels, origin bottom left): three game
    # buttons a slot (86) apart above the difficulty line, before, with and after the button.
    @staticmethod
    def page(button, resume, campaign, save, shown=True, campaign_down="Save_and_Quit", save_down=None, button_up=None):
        # With the button shown it is linked in under the lowest game button (Save and Quit).
        save_down = save_down or ("K2C_Cheats_Button" if shown else "Save")
        button_up = button_up or ("Save_and_Quit" if shown else "-")

        def line(label, name, rect, state="shown", up="-", down="-"):
            x0, y0 = rect
            return (f'{label}: {name} [{state}] screen=({x0},{y0})-({x0 + 364},{y0 + 80}) text="{name.upper()}" '
                    f'label_w=50 box_w=92 font=8 overflow=Wrap nav=Explicit up={up} down={down} [Button]')
        return [
            "screen: 1898x945",
            line("button", "K2C Cheats Button", button, "shown" if shown else "hidden", up=button_up,
                 down="Event_Button" if shown else "-").replace("Explicit", "Explicit" if shown else "Automatic"),
            line("  sibling Resume Game", "Resume Game", resume, up="Event_Button", down="Campaign"),
            line("  sibling Campaign", "Campaign", campaign, up="Resume_Game", down=campaign_down),
            line("  sibling Save and Quit", "Save and Quit", save, up="Campaign", down=save_down),
            "column: Buttons group=VerticalLayoutGroup align=LowerCenter pad=(0,0,8,8) slot=23.5 shifted=no "
            "pivot_game=0.5 screen=(109,65)-(473,630) fitter=True rect_h=155.5 pivot_y=0.5",
            'difficulty: DifficultyTextPanel [shown] screen=(109,44)-(582,87) text="DIFFICULTY" label_w=51 box_w=51 font=8 overflow=Wrap []',
            'version: GameVersionPanel [shown] screen=(1135,44)-(1789,87) text="KINGDOM" label_w=114 box_w=114 font=8 overflow=Wrap []',
            "  other Blazon Editor: Blazon Editor [shown] screen=(847,555)-(1051,846) nav=Explicit up=- down=- [Button]",
        ]

    def before(self):
        return touch.console_dump_rows(self.page((109, 9), (109, 265), (109, 180), (109, 94), shown=False))

    def on(self, **kwargs):
        args = dict(button=(109, 94), resume=(109, 351), campaign=(109, 266), save=(109, 180))
        args.update(kwargs)
        return touch.console_dump_rows(self.page(args["button"], args["resume"], args["campaign"], args["save"],
                                                 campaign_down=args.get("campaign_down", "Save_and_Quit"),
                                                 save_down=args.get("save_down"), button_up=args.get("button_up")))

    def test_navigation_and_column_are_read(self):
        rows = {r["label"]: r for r in self.before()}
        self.assertEqual((rows["sibling Campaign"]["up"], rows["sibling Campaign"]["down"]), ("Resume_Game", "Save_and_Quit"))
        self.assertEqual(rows["other Blazon Editor"]["nav"], "Explicit")
        self.assertEqual(rows["difficulty"]["rect"], [109, 44, 582, 87])
        column = touch.console_dump_column(self.page((109, 9), (109, 265), (109, 180), (109, 94), shown=False))
        self.assertEqual(column["screen_size"], [1898, 945])
        self.assertEqual(column["screen"], "(109,65)-(473,630)")
        self.assertEqual((column["name"], column["align"], column["pivot_y"], column["shifted"]), ("Buttons", "LowerCenter", "0.5", "no"))

    def test_a_column_one_slot_up_has_no_problems(self):
        self.assertEqual(touch.console_button_problems(self.on(), 1898, 945, before=self.before()), [])
        back = touch.console_dump_rows(self.page((109, 9), (109, 265), (109, 180), (109, 94), shown=False))
        self.assertEqual(touch.console_button_problems(self.on(), 1898, 945, before=self.before(), after=back), [])

    def test_a_column_grown_down_onto_the_difficulty_line(self):
        # the game's own layout: half a slot up, half a slot down
        problems = " | ".join(touch.console_button_problems(
            self.on(button=(51, 51), resume=(109, 308), campaign=(109, 223), save=(109, 137)), 1898, 945, before=self.before()))
        self.assertIn("over difficulty DifficultyTextPanel", problems)
        self.assertIn("not where Save and Quit was", problems)
        self.assertIn("one slot (86) up", problems)

    def test_changed_links_and_a_column_not_back(self):
        problems = touch.console_button_problems(self.on(campaign_down="K2C_Cheats_Button"), 1898, 945, before=self.before())
        self.assertTrue(any("Campaign links up/down" in p for p in problems), problems)
        stuck = touch.console_dump_rows(self.page((109, 9), (109, 351), (109, 266), (109, 180), shown=False))
        problems = touch.console_button_problems(self.on(), 1898, 945, before=self.before(), after=stuck)
        self.assertTrue(any("not back at" in p for p in problems), problems)

    def test_a_button_a_gamepad_cannot_reach(self):
        # The game's lowest button still links past the new one, or the new one does not link back.
        problems = touch.console_button_problems(self.on(save_down="Save"), 1898, 945, before=self.before())
        self.assertTrue(any("Save and Quit links up/down Campaign/Save, under it is DEBUG CONSOLE" in p for p in problems), problems)
        problems = touch.console_button_problems(self.on(button_up="-"), 1898, 945, before=self.before())
        self.assertTrue(any("DEBUG CONSOLE's up link is -, not Save_and_Quit" in p for p in problems), problems)

    def test_keyboard_cover(self):
        self.assertTrue(touch.covered_by((100, 700, 300, 60), [0, 600, 2400, 1080]))
        self.assertFalse(touch.covered_by((100, 300, 300, 60), [0, 600, 2400, 1080]))
        self.assertIsNone(touch.covered_by((100, 300, 300, 60), None))


if __name__ == "__main__":
    unittest.main()
