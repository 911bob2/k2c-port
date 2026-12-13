# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quality-of-life options on the desktop rig (docs/port/mod-settings.md): the settings store and its
automation commands, the Mod page driven like a player drives it, the coin and stamina numbers
against the game's own values, the zoom against the cameras, persistence across a restart, and
co-op state hashes with the options on at one side and off at the other.

Boots real game instances, so it runs only with K2C_RUN_QOL=1:
    K2C_RUN_QOL=1 python -m unittest tests.integration.test_qol -v
The co-op class also needs what the multiplayer suite needs (a relay build).
"""
from __future__ import annotations

import os
import unittest

from tests.integration import mp_support as mp

RUN = os.environ.get("K2C_RUN_QOL") == "1"
SKIP_REASON = "boots game instances; run with K2C_RUN_QOL=1"
#: A folder to write each class's scenario results to as JSON (evidence for a report); unset: none.
RESULTS = os.environ.get("K2C_QOL_RESULTS")


def keep_results(name: str, results: dict) -> None:
    if not RESULTS:
        return
    import json
    from pathlib import Path
    folder = Path(RESULTS)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")

TOGGLES = ("hud.coins", "hud.stamina")
OVERLAY = "net.overlay"
NAME = "player.name"
SIZE = "hud.size"
FONT = "hud.font"
ZOOM = "view.zoom"
LIVE = "test.live"
#: The stand-in pad of the rig (K2C_PAD_TEST, tests/integration/test_pad_rig.py): an Xbox pad in the
#: browser's standard layout; 13 is the d-pad's down.
PAD_NAME = "Xbox 360 Controller (XInput STANDARD GAMEPAD)"
PAD_DOWN = 13
#: The row a finger taps before the pad takes over: a choice, so a label tap changes nothing.
TAP_ROW = SIZE
#: Then a toggle row's label: the toggle's button leaves nothing selected as the finger lifts.
TAP_TOGGLE = "hud.coins"
#: The room between the description's line and the build's line (PageLayout.DescriptionGap).
DESCRIPTION_GAP = 6
#: The Mod page's rows keep the size the interface review set: the game's TUTORIALS row (22 units
#: high on the emulator), its label in the menu font at 8 (docs/port/mod-settings.md, "Room").
MIN_ROW_HEIGHT = 21
LABEL_SIZE = 8


def stamina_percent(stamina: float) -> int:
    return max(0, min(100, int(stamina * 100 + 0.0001)))


def settings(game) -> dict[str, dict]:
    return {entry["key"]: entry for entry in game.request("mod_settings")["entries"]}


def rows(reply: dict) -> dict[str, dict]:
    return {row["key"]: row for row in reply["rows"]}


def overlaps(a, b) -> bool:
    """Two [x, y, w, h] rectangles share an area (touching edges do not count)."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def coin_line(player: dict) -> str:
    """The number alone, or "36 COINS  4 GEMS" while the monarch carries gems."""
    return f"{player['coins']} COINS  {player['gems']} GEMS" if player["gems"] > 0 else str(player["coins"])


def expected_hud(player: dict, coins: bool, stamina: bool) -> str:
    lines = []
    if coins:
        lines.append(coin_line(player))
    if stamina and "stamina" in player:
        suffix = " TIRED" if player["tired"] else " FED" if player["well_fed"] > 0 else ""
        lines.append(f"{stamina_percent(player['stamina'])}%{suffix}")
    return "\n".join(lines)


@unittest.skipUnless(RUN, SKIP_REASON)
class QolOnTheRig(unittest.TestCase):
    """One instance: defaults, page, HUD, zoom; then a restart of the same data folder."""

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing and "relay" not in missing and "Go toolchain" not in missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.rig_module = rig
        cls.rig = mp.rig()
        cls.r = {}
        # The stand-in pad is there for the touch-then-pad step on the Mod page; it is plugged in
        # only for that step.
        cls.instance = rig.launch(cls.rig, "qol-rig", automation=True, extra_env={"K2C_PAD_TEST": "1"})
        cls.game = cls.instance.client(timeout=150)
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = list(cls.game.events) if cls.game else []
            cls._stop()
            keep_results("qol-rig", cls.r)

    @classmethod
    def _stop(cls):
        if getattr(cls, "game", None) is not None:
            try:
                cls.game.quit()
            except Exception:
                pass
            cls.instance.wait(30)
            cls.game.close()
            cls.game = None
        cls.instance.kill()

    @classmethod
    def _scenario(cls):
        r, g = cls.r, cls.game
        r["defaults"] = settings(g)
        r["new_game"] = g.new_game()
        r["zoom_start"] = g.request("mod_zoom")
        r["hud_off"] = g.request("mod_hud")

        # The page, as a player uses it: open, flip both toggles on, step the zoom, back.
        r["open"] = g.request("mod_ui", action="open", timeout=60)
        # Freshly opened, the first touch is a tap on the lower marker: the page keeps a row lit
        # and described (it was the first row, selected by the page as it opened).
        r["fresh_marker"] = g.request("mod_ui", action="tap", value="below", check=False)
        r["fresh_marker_fit"] = g.request("mod_ui", action="fit")
        g.request("mod_ui", action="tap", value="above", check=False)
        r["fit"] = g.request("mod_ui", action="fit")
        r["press"] = {key: g.request("mod_ui", action="press", key=key) for key in TOGGLES}
        # The size entry shows only while a number is on: both off hides it at once, on shows it.
        r["press_off"] = [g.request("mod_ui", action="press", key=key) for key in TOGGLES]
        r["press_on"] = [g.request("mod_ui", action="press", key=key) for key in TOGGLES]
        r["press_zoom"] = g.request("mod_ui", action="press", key=ZOOM)
        cls._live_toggle()
        cls._fullest_page()
        r["after_page"] = settings(g)
        r["back"] = g.request("mod_ui", action="back")
        r["close"] = g.request("mod_ui", action="close")
        r["state_after_menu"] = g.state()

        # The numbers against the game's values: standing, then after galloping a while.
        r["hud_on"] = cls._hud_pair()
        g.request("input", move=1, gallop=True, seconds=6, timeout=30)
        r["hud_gallop"] = cls._hud_pair()
        r["player"] = g.request("player")

        # Each number size, then the placement rule for pouches the single-player screen lacks.
        r["hud_size"] = []
        for index in range(3):
            g.request("mod_settings", action="set", key=SIZE, value=str(index))
            r["hud_size"].append(cls._hud_pair())
        g.request("mod_settings", action="reset", key=SIZE)
        # The plain font, then the game's again.
        g.request("mod_settings", action="set", key=FONT, value="1")
        r["hud_clear"] = cls._hud_pair()
        g.request("mod_settings", action="reset", key=FONT)
        r["hud_game_font"] = cls._hud_pair()
        w, h = r["hud_size"][0]["screen"]
        r["layout_low"] = g.request("mod_hud", action="layout", pouch=f"{w - 50},10,40,40", text="120,40", gap="2")
        r["layout_top_left"] = g.request("mod_hud", action="layout", pouch=f"0,{h - 40},40,40", text="120,40", gap="2")
        r["layout_tall"] = g.request("mod_hud", action="layout", pouch=f"100,{h // 2 + 10},40,{h // 2 - 20}",
                                     text=f"60,{h - 20}", gap="2")

        # Zoom: each step, then the game's own choice again.
        r["zoom_steps"] = []
        for step in r["zoom_start"]["steps"]:
            r["zoom_steps"].append(g.request("mod_zoom", action="set", value=f"{step}x"))
        r["zoom_default"] = g.request("mod_zoom", action="set", value="Game default")
        top = r["zoom_start"]["steps"][-1]
        r["zoom_kept"] = g.request("mod_zoom", action="set", value=f"{top}x")

        # Off again: nothing drawn.
        g.request("mod_settings", action="set", key="hud.coins", value="off")
        g.request("mod_settings", action="set", key="hud.stamina", value="off")
        r["hud_off_again"] = g.request("mod_hud")
        g.request("mod_settings", action="set", key="hud.coins", value="on")
        r["save"] = g.save()

        # A restart of the same data folder keeps the values and applies the zoom.
        cls._stop()
        cls.instance = cls.rig_module.launch(cls.rig, "qol-rig", automation=True, fresh=False)
        cls.game = g = cls.instance.client(timeout=150)
        # The zoom's steps are known once the game's screen manager runs (in the game, not on the
        # title screen); until then the stored index is kept as it is.
        r["at_boot"] = settings(g)
        r["continue"] = g.request("continue_game", timeout=260)
        mp.wait_until(lambda: g.request("mod_zoom")["steps"], 60, what="the zoom steps of the screen")
        r["after_restart"] = settings(g)
        r["zoom_after_restart"] = g.request("mod_zoom")
        r["hud_after_restart"] = cls._hud_pair()

    @classmethod
    def _live_toggle(cls):
        """The automation-only live toggle "test.live" on the open page."""
        import time
        r, g = cls.r, cls.game
        live = lambda **fields: g.request("mod_settings", action="test_live", **fields)
        r["live_new"] = live(refuse="0", visible="1", outside="0")
        r["live_press"] = g.request("mod_ui", action="press", key=LIVE)
        r["live_get_on"] = g.request("mod_settings", action="get", key=LIVE)
        r["live_outside_off"] = live(outside="0", refresh="1")
        live(refuse="1")
        r["live_refused_press"] = g.request("mod_ui", action="press", key=LIVE)
        r["live_refused_set"] = g.request("mod_settings", action="set", key=LIVE, value="on")
        r["live_outside_on"] = live(refuse="0", outside="1", refresh="1")
        live(outside="0")  # no Refresh: the open page finds out by itself
        time.sleep(0.6)
        r["live_polled"] = g.request("mod_ui")
        r["live_hidden"] = live(visible="0", refresh="1")
        live(visible="1")
        time.sleep(0.6)
        r["live_shown_again"] = g.request("mod_ui")
        r["live_set"] = g.request("mod_settings", action="set", key=LIVE, value="on")
        r["live_reset"] = g.request("mod_settings", action="reset", key=LIVE)
        r["live_list"] = settings(g)

    @classmethod
    def _fullest_page(cls):
        """The page with every entry the registry can show: both numbers on (number size and font
        shown) and the test live row: more rows than the panel holds. The fit check, then every row
        reached by the pad (move) and by taps (the markers), and each one changed and put back."""
        r, g = cls.r, cls.game
        ui = lambda action, **fields: g.request("mod_ui", action=action, check=False, **fields)
        r["full_state"] = ui("state")
        r["full_fit"] = ui("fit")
        # The pad: up to BACK from wherever the selection is, then down through every row to BACK
        # (the fit check after each step), then up through every row to BACK again.
        for _ in range(40):
            if ui("move", value="up").get("selected") == "BACK":
                break
        for name, direction in (("pad_down", "down"), ("pad_up", "up")):
            steps = []
            for _ in range(40):
                state = ui("move", value=direction)
                steps.append((state, ui("fit")))
                if not state.get("ok") or state.get("selected") == "BACK":
                    break
            r[name] = steps
        # Taps: the marker above until the top, then the marker below until the end.
        state = ui("state")
        for _ in range(20):
            if not state.get("more_above"):
                break
            state = ui("scroll", value="up")
        steps = [(state, ui("fit"))]
        for _ in range(20):
            if not steps[-1][0].get("more_below"):
                break
            state = ui("scroll", value="down")
            steps.append((state, ui("fit")))
        r["taps"] = steps
        # Every row changed through its own control while shown, then put back.
        changes = {}
        for row in r["full_state"].get("rows", []):
            if not row["visible"]:
                continue
            key = row["key"]
            state = ui("state")
            for _ in range(20):
                if not state.get("more_above"):
                    break
                state = ui("scroll", value="up")
            for _ in range(20):
                if rows(state)[key]["shown"] or not state.get("more_below"):
                    break
                state = ui("scroll", value="down")
            shown = rows(state)[key]["shown"]
            if row["kind"] == "text":
                changed = ui("type", key=key, value="Tester")
                back = ui("type", key=key, value="")
            elif row["kind"] == "choice":
                changed = ui("press", key=key)
                back = ui("press", key=key, value="-1")
            else:
                changed = ui("press", key=key)
                back = ui("press", key=key)
            value = lambda reply: rows(reply)[key]["value"] if reply.get("ok") else reply.get("error")
            changes[key] = {"shown": shown, "before": row["value"], "changed": value(changed), "back": value(back)}
        r["changes"] = changes
        r["full_fit_after"] = ui("fit")
        cls._touch_then_pad()

    @classmethod
    def _pad(cls, action, **fields):
        """The rig's stand-in pad (K2C_PAD_TEST): connect, set, release, disconnect. The browser
        class plugs in the page's stand-in pad instead."""
        return cls.game.request("pad", action=action, check=False, **fields)

    @classmethod
    def _touch_then_pad(cls):
        """A finger taps a row's label, then a pad's d-pad is pressed twice: what the page reports
        must be what it draws at each step, and the pad must take over as in the game's menus.
        The same with the automation's move instead of the pad."""
        import time
        r, g = cls.r, cls.game
        ui = lambda action, **fields: g.request("mod_ui", action=action, check=False, **fields)
        steps = {"settings_before": settings(g)}
        state = ui("state")
        for _ in range(20):
            if not state.get("more_above"):
                break
            state = ui("scroll", value="up")
        # A choice's label: a tap selects the row (its arrow, so the pad goes on from there) and
        # changes nothing (a toggle's label flips its toggle on a second tap).
        steps["label"] = ui("tap", key=TAP_ROW, value="label")
        # Then a toggle row's label, the row not lit: the tap only selects it, and the toggle's
        # button clears the event system's selection as the finger lifts (Menu.OnPointerExit), so
        # nothing is selected there while the row is lit.
        steps["tap"] = ui("tap", key=TAP_TOGGLE, value="label")
        steps["connect"] = cls._pad("connect", name=PAD_NAME, maps=True)
        time.sleep(0.5)
        steps["connected"] = ui("state")
        for name in ("pad_1", "pad_2"):
            cls._pad("set", pressed=[PAD_DOWN])
            time.sleep(0.12)
            cls._pad("release")
            time.sleep(0.6)
            steps[name] = ui("state")
            steps[name + "_report"] = g.request("pad_report", check=False)
        cls._pad("disconnect")
        ui("tap", key=TAP_ROW, value="label")
        steps["tap_again"] = ui("tap", key=TAP_TOGGLE, value="label")
        steps["move_1"] = ui("move", value="down")
        steps["move_2"] = ui("move", value="down")
        steps["settings_after"] = settings(g)
        r["touch_then_pad"] = steps

    @classmethod
    def _hud_pair(cls) -> dict:
        # The HUD is drawn after the game's update; give it a few frames, then read both. The
        # numbers show while the pouch does: show_pouch fades it in as paying does, then replies.
        import time
        time.sleep(0.3)
        return cls.game.request("mod_hud", action="show_pouch")

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_everything_is_off_by_default(self):
        defaults = self.result("defaults")
        for key in TOGGLES:
            self.assertIn(key, defaults)
            self.assertEqual(defaults[key]["kind"], "toggle")
            self.assertEqual(defaults[key]["value"], 0)
            self.assertEqual(defaults[key]["default"], 0)
        self.assertEqual(defaults[ZOOM]["kind"], "choice")
        self.assertEqual(defaults[ZOOM]["value"], 0)
        self.assertEqual(defaults[SIZE]["kind"], "choice")
        self.assertEqual(defaults[SIZE]["options"], ["Small", "Medium", "Large"])
        self.assertEqual((defaults[SIZE]["value"], defaults[SIZE]["default"]), (0, 0), "Small is the default size")
        self.assertFalse(defaults[SIZE]["visible"], "the size entry shows while both numbers are off")
        self.assertEqual(defaults[FONT]["kind"], "choice")
        self.assertEqual(defaults[FONT]["options"], ["Game", "Clear"])
        self.assertEqual((defaults[FONT]["value"], defaults[FONT]["default"]), (0, 0), "the game's font is the default")
        self.assertFalse(defaults[FONT]["visible"], "the font entry shows while both numbers are off")
        self.assertNotIn(LIVE, defaults, "the test live toggle exists before anything asked for it")
        hud = self.result("hud_off")
        self.assertEqual(hud["scale"], 0, "the HUD canvas exists while both toggles are off")
        self.assertFalse(any(p["drawn"] for p in hud["players"]))

    def test_game_default_zoom_is_the_games_choice(self):
        zoom = self.result("zoom_start")
        self.assertEqual(zoom["setting_text"], "Game default")
        self.assertEqual(zoom["zoom"], zoom["min"])
        self.assertEqual(zoom["steps"], list(range(zoom["min"], zoom["max"] + 1)))

    def test_the_page_opens_and_flips_by_its_own_controls(self):
        self.assertTrue(self.result("open")["open"])
        opened = rows(self.result("open"))
        self.assertEqual(opened["hud.coins"]["label"], "SHOW COIN COUNT")
        self.assertEqual(opened["hud.coins"]["value"], "OFF")
        self.assertFalse(opened[SIZE]["visible"])
        self.assertTrue(rows(self.result("press")["hud.coins"])[SIZE]["visible"], "coins on did not show the size entry")
        off = self.result("press_off")
        self.assertTrue(rows(off[0])[SIZE]["visible"], "the size entry hid while stamina was still on")
        self.assertFalse(rows(off[1])[SIZE]["visible"], "both off did not hide the size entry")
        self.assertTrue(rows(self.result("press_on")[0])[SIZE]["visible"])
        for key in TOGGLES:
            row = {row["key"]: row for row in self.result("press")[key]["rows"]}[key]
            self.assertTrue(row["toggle_on"], key)
            self.assertEqual(row["value"], "ON")
            self.assertEqual(self.result("after_page")[key]["value"], 1)
        self.assertEqual(self.result("after_page")[ZOOM]["value"], 1)
        self.assertFalse(self.result("back")["open"])
        self.assertTrue(self.result("back")["menu_shown"], "BACK closed more than the page")
        self.assertFalse(self.result("close")["menu_shown"])
        self.assertEqual(self.result("state_after_menu")["game_state"], "Playing")

    def test_every_description_fits_its_row(self):
        fit = self.result("fit")
        self.assertGreater(fit["width"], 0)
        self.assertGreater(fit["row_height"], 0)
        keys = [entry["key"] for entry in fit["entries"]]
        for key in (*TOGGLES, SIZE, FONT, ZOOM):
            self.assertIn(key, keys)
        for entry in fit["entries"]:
            self.assertLessEqual(entry["height"], fit["row_height"] + 0.5, f"{entry['key']} is taller than the row: {fit}")
            self.assertEqual(entry["unsafe"], "", f"{entry['key']} uses letters the menu font lacks")
            self.assertLessEqual(entry["length"], 125, entry["key"])

    def test_the_fullest_page_fits_the_panel(self):
        fit, state = self.result("full_fit"), self.result("full_state")
        visible = [row["key"] for row in state["rows"] if row["visible"]]
        self.assertIn(LIVE, visible)
        for key in (*TOGGLES, SIZE, FONT, ZOOM, OVERLAY, NAME):
            self.assertIn(key, visible, f"{key} is not on the page")
        self.assertGreater(len(visible), fit["capacity"], f"the fullest page did not need to scroll: {fit}")
        self.assertTrue(fit["clean"], fit["problems"])
        self.assertEqual(fit["problems"], [])
        self.assertTrue(fit["more_below"] and fit["marker_below"], f"no marker for the rows below: {fit}")
        shown = [row for row in fit["rows"] if row["shown"]]
        self.assertEqual(len(shown), fit["capacity"])
        for row in fit["rows"]:
            if row["visible"]:
                self.assertTrue(row["wired"], f"{row['key']} is not in the pad's path")
                self.assertAlmostEqual(row["height"], fit["game_row_height"], delta=0.01, msg=f"{row['key']}: not the game's row height")
                self.assertEqual(row["label_size"], fit["game_label_size"], f"{row['key']}: the label is not the menu's size")
        # Not smaller than the interface review left them (22 units and 8 on the emulator; the
        # rig's canvas scale gives the game's row 21.6).
        self.assertGreaterEqual(fit["game_row_height"], MIN_ROW_HEIGHT)
        self.assertGreaterEqual(fit["game_label_size"], LABEL_SIZE)
        inside = fit["inside"]
        for name in ("description_rect", "version_rect"):
            box = fit[name]
            self.assertGreaterEqual(box[1], inside[1] - 0.5, f"{name} {box} below the panel {inside}")
        self.assertTrue(self.result("full_fit_after")["clean"], self.result("full_fit_after")["problems"])

    def test_the_pad_reaches_every_row(self):
        visible = [row["key"] for row in self.result("full_state")["rows"] if row["visible"]]
        for name, order in (("pad_down", visible), ("pad_up", list(reversed(visible)))):
            steps = self.result(name)
            selected = [state.get("selected") for state, _ in steps]
            self.assertEqual(selected, order + ["BACK"], f"{name}: {[s.get('error') for s, _ in steps if not s.get('ok')]}")
            for state, fit in steps:
                key = state["selected"]
                if key != "BACK":
                    self.assertTrue(rows(state)[key]["shown"], f"{name}: {key} selected but not shown")
                self.assertTrue(fit["clean"], f"{name} at {key}: {fit['problems']}")
            # Where moving brought a row out of sight in, the next one that way came in too.
            for before, (state, _) in zip([None] + steps[:-1], steps):
                key = state["selected"]
                if before is None or key == "BACK" or before[0]["first"] == state["first"]:
                    continue
                index = visible.index(key)
                beyond = index + 1 if name == "pad_down" else index - 1
                if 0 <= beyond < len(visible):
                    self.assertTrue(rows(state)[visible[beyond]]["shown"], f"{name} to {key}: the row beyond it is not in sight")

    def test_taps_reach_and_change_every_row(self):
        steps = self.result("taps")
        visible = [row["key"] for row in self.result("full_state")["rows"] if row["visible"]]
        reached = set()
        for state, fit in steps:
            self.assertTrue(state.get("ok"), state.get("error"))
            reached |= {row["key"] for row in state["rows"] if row["shown"]}
            self.assertTrue(fit["clean"], f"after a tap: {fit['problems']}")
            if state["selected"] not in ("", "BACK"):
                self.assertTrue(rows(state)[state["selected"]]["shown"], f"{state['selected']} selected but scrolled away")
        self.assertEqual(reached, set(visible), "rows no tap on a marker shows")
        self.assertFalse(steps[0][0]["more_above"])
        self.assertFalse(steps[-1][0]["more_below"])
        self.assertGreater(len(steps), 1, "the markers never scrolled")
        changes = self.result("changes")
        self.assertEqual(set(changes), set(visible))
        for key, change in changes.items():
            self.assertTrue(change["shown"], f"{key}: taps on the markers did not bring it in")
            self.assertNotEqual(change["changed"], change["before"], f"{key} did not change: {change}")
            self.assertEqual(change["back"], change["before"], f"{key} did not go back: {change}")

    def test_a_marker_tap_on_a_fresh_page_keeps_its_row(self):
        opened, tapped = self.result("open"), self.result("fresh_marker")
        self.assertTrue(tapped.get("ok"), tapped.get("error"))
        self.assertTrue(opened["selected"], f"the freshly opened page has no row: {opened}")
        self.assertTrue(tapped["more_above"], "the tap below did not scroll")
        self.assertNotIn(tapped["selected"], ("", "BACK"), f"no row is lit after the tap: {tapped}")
        self.assertTrue(rows(tapped)[tapped["selected"]]["shown"], "the lit row is scrolled out of sight")
        self.assertTrue(tapped["description"], "the description went blank")
        self.assertEqual(tapped["focus"], "", "a finger left something selected (the game clears it)")
        self.assertTrue(self.result("fresh_marker_fit")["clean"], self.result("fresh_marker_fit")["problems"])

    def test_touch_then_pad(self):
        steps = self.result("touch_then_pad")
        label = steps["label"]
        self.assertTrue(label.get("ok"), label.get("error"))
        # A label tap selects its row: lit, described and selected in the event system alike.
        self.assertEqual((label["selected"], label["focus"]), (TAP_ROW, TAP_ROW), label)
        self.assertTrue(label["description"], "the tapped row is lit but not described")
        tap = steps["tap"]
        self.assertTrue(tap.get("ok"), tap.get("error"))
        # After the toggle label's tap that row is lit and described (what the page draws is what
        # it reports), and the event system has nothing selected.
        self.assertEqual(tap["selected"], TAP_TOGGLE, tap)
        self.assertTrue(tap["description"], "the lit row is not described")
        self.assertEqual(tap["focus"], "", "a finger left something selected")
        self.assertTrue(steps["connect"].get("ok"), steps["connect"].get("error"))
        # The game's menus: with nothing selected, the first stick or d-pad input selects the
        # panel's own button (Menu.Update, canvasGroupsButtons): BACK here, no row lit.
        first, second = steps["pad_1"], steps["pad_2"]
        self.assertEqual((first["selected"], first["focus"]), ("BACK", "BACK"),
                         (first, steps["pad_1_report"].get("selected_path")))
        self.assertEqual(first["description"], "", "a row stayed described with BACK selected")
        # The next press walks on from BACK to the first row, as the pad does everywhere.
        visible = [row["key"] for row in second["rows"] if row["visible"]]
        self.assertEqual((second["selected"], second["focus"]), (visible[0], visible[0]), second)
        self.assertTrue(rows(second)[visible[0]]["shown"])
        # mod_ui move after a touch does what the pad did.
        self.assertTrue(steps["tap_again"].get("ok"), steps["tap_again"].get("error"))
        self.assertEqual((steps["tap_again"]["selected"], steps["tap_again"]["focus"]), (TAP_TOGGLE, ""), steps["tap_again"])
        self.assertEqual((steps["move_1"]["selected"], steps["move_1"]["focus"]), ("BACK", "BACK"), steps["move_1"])
        self.assertEqual(steps["move_2"]["selected"], visible[0], steps["move_2"])
        # A first tap on a label and d-pad steps change no setting.
        values = lambda entries: {key: entry["value"] for key, entry in entries.items()}
        self.assertEqual(values(steps["settings_after"]), values(steps["settings_before"]))

    def test_scrolled_rows_are_not_in_the_touch_report(self):
        for name in ("fit", "full_fit", "fresh_marker_fit"):
            fit = self.result(name)
            for row in fit["rows"]:
                if row["visible"]:
                    self.assertEqual(row["tappable"], row["shown"], f"{name}: {row['key']} shown {row['shown']}, tappable {row['tappable']}")

    def test_the_description_keeps_its_gap_to_the_build_line(self):
        for name in ("fit", "full_fit", "fresh_marker_fit"):
            fit = self.result(name)
            self.assertTrue(fit["description_bottom_aligned"], name)
            self.assertGreaterEqual(fit["description_gap"], DESCRIPTION_GAP - 0.5, f"{name}: {fit['description_gap']}")
            self.assertLessEqual(fit["description_gap"], DESCRIPTION_GAP + 0.5, f"{name}: {fit['description_gap']}")

    def test_hud_matches_the_game(self):
        for key in ("hud_on", "hud_gallop"):
            hud = self.result(key)
            player = hud["players"][0]
            self.assertTrue(player["drawn"], key)
            shown = player["shown"].split("\n")
            self.assertEqual(shown[0], coin_line(player), key)
            self.assertGreater(player["alpha"], 0.5, f"{key}: drawn while the pouch is faded out")
            percent = int(shown[1].split("%")[0])
            self.assertLessEqual(abs(percent - player["stamina_percent"]), 2, f"{key}: {shown[1]} vs {player['stamina']}")
            self.assertEqual(hud["players"][1]["shown"], "", "a second monarch that is not playing shows nothing")
        self.assertEqual(self.result("hud_on")["players"][0]["coins"], self.result("player")["coins"])
        self.assertLess(self.result("hud_gallop")["players"][0]["stamina"], 1.0, "galloping did not use stamina")

    def test_number_sizes(self):
        from k2c.touch import hud_size_problems
        sizes = self.result("hud_size")
        for index, hud in enumerate(sizes):
            self.assertEqual(hud["size"], index)
            self.assertEqual(hud["size_text"], ["Small", "Medium", "Large"][index])
            self.assertEqual(hud["multiplier"], index + 1)
            pixel = hud["pixel"]
            self.assertGreaterEqual(pixel, 1)
            self.assertEqual(pixel, round(pixel), "the game pixel is not a whole number of screen pixels")
            # whole screen pixels per text pixel: the size's, or fewer where two lines would take
            # more than a twelfth of the player's view
            self.assertEqual(hud["scale"], hud["text_scale"])
            self.assertLessEqual(hud["text_scale"], pixel * (index + 1))
            player = hud["players"][0]
            self.assertTrue(player["drawn"], f"size {index}: {hud}")
            text, pouch, units = player["text_rect"], player["pouch_rect"], player["text_units"]
            self.assertAlmostEqual(text[2], units[0] * hud["text_scale"], delta=1, msg=f"size {index}: {hud}")
            # centred under or above the pouch, or level beside it when centred does not fit
            if player["side"] in ("below", "above"):
                self.assertAlmostEqual(text[0] + text[2] / 2, pouch[0] + pouch[2] / 2, delta=1.5, msg=f"size {index}: not centred")
                if player["side"] == "below":
                    self.assertLessEqual(text[1] + text[3], pouch[1] + 0.5, f"size {index}: not under the pouch")
            else:
                self.assertIn(player["side"], ("left", "right"))
        self.assertEqual(hud_size_problems(sizes), [])

    def test_clear_font(self):
        clear, game = self.result("hud_clear"), self.result("hud_game_font")
        self.assertEqual((clear["font"], clear["font_text"]), (1, "Clear"))
        self.assertTrue(clear["clear_source"], "no plain font was found")
        self.assertNotEqual(clear["font_name"], game["font_name"])
        # The same lines in either font; the stamina number moves on between the two readings
        # (the steed rests), so that line is compared by its form only.
        clear_lines = clear["players"][0]["shown"].split("\n")
        game_lines = game["players"][0]["shown"].split("\n")
        self.assertEqual(clear_lines[0], game_lines[0])
        self.assertEqual(len(clear_lines), len(game_lines))
        for line in clear_lines[1:] + game_lines[1:]:
            self.assertRegex(line, r"^\d{1,3}%( FED| TIRED)?$")
        self.assertTrue(clear["players"][0]["drawn"])
        self.assertEqual((game["font"], game["font_text"]), (0, "Game"))

    def test_layout_rule(self):
        w, h = self.result("layout_low")["screen"]
        # pouch at (w-50, 10) 40x40, bottom right: centred above it would leave the screen, so the
        # text goes level beside it, on the left where there is room
        low = self.result("layout_low")["rect"]
        self.assertEqual(low[0] + 120 + 2, w - 50, "the text is not left of the pouch")
        self.assertEqual(low[1], 10, "the text is not level with the pouch")
        top = self.result("layout_top_left")["rect"]  # pouch in the top left corner: right of it
        self.assertEqual(top[0], 40 + 2, "the text is not right of the pouch")
        self.assertEqual(top[1], h - 40, "the text is not level with the pouch")
        tall = self.result("layout_tall")["rect"]  # a text that fits neither under nor above: kept inside
        self.assertGreaterEqual(tall[1] + tall[3], 0)
        self.assertLessEqual(tall[1] + tall[3], h)
        self.assertGreaterEqual(tall[1], 0)

    def test_live_toggle(self):
        new = self.result("live_new")
        self.assertEqual((new["kind"], new["value"], new["stored"]), ("live_toggle", 0, False))
        self.assertEqual(rows(new["ui"])[LIVE]["value"], "OFF")
        self.assertEqual(rows(new["ui"])[LIVE]["kind"], "live_toggle")
        pressed = rows(self.result("live_press"))[LIVE]
        self.assertTrue(pressed["toggle_on"], "a tap did not turn the live toggle on")
        self.assertEqual(pressed["value"], "ON")
        self.assertEqual(self.result("live_get_on")["value"], 1)
        self.assertEqual(rows(self.result("live_outside_off")["ui"])[LIVE]["value"], "OFF")
        refused = rows(self.result("live_refused_press"))[LIVE]
        self.assertFalse(refused["toggle_on"], "a refused change left the row on")
        self.assertEqual(refused["value"], "OFF")
        self.assertEqual(self.result("live_refused_set")["value"], 0, "set did not report the value after a refusal")
        outside = self.result("live_outside_on")
        self.assertTrue(outside["backing"])
        self.assertEqual(rows(outside["ui"])[LIVE]["value"], "ON", "Refresh did not show an outside change at once")
        self.assertEqual(rows(self.result("live_polled"))[LIVE]["value"], "OFF", "the open page did not re-read the live value")
        self.assertFalse(rows(self.result("live_hidden")["ui"])[LIVE]["visible"], "the live row did not hide on Refresh")
        self.assertTrue(rows(self.result("live_shown_again"))[LIVE]["visible"], "the open page did not re-read the visibility")
        self.assertEqual(self.result("live_set")["value"], 1)
        self.assertEqual(self.result("live_reset")["value"], 0, "reset did not call set(false)")
        listed = self.result("live_list")[LIVE]
        self.assertEqual((listed["kind"], listed["stored"]), ("live_toggle", False))
        for key in ("live_new", "live_set", "live_reset"):
            self.assertFalse(self.result(key)["stored"], key)

    def test_live_toggle_is_not_stored(self):
        self.result("live_list")
        files = list(self.instance.root.rglob("prefs.json"))
        self.assertTrue(files, f"no prefs.json under {self.instance.root}")
        text = "\n".join(f.read_text(encoding="utf-8", errors="replace") for f in files)
        self.assertIn("K2C.Mod.hud.coins", text, "the preference file found is not the instance's")
        self.assertNotIn("K2C.Mod." + LIVE, text)

    def test_zoom_steps_set_the_cameras(self):
        start = self.result("zoom_start")
        for step, reply in zip(start["steps"], self.result("zoom_steps")):
            self.assertEqual(reply["zoom"], step)
            size = reply["screen_height"] / 32 / 2 / step
            self.assertAlmostEqual(reply["orthographic_size"], size, places=3)
            main = [c for c in reply["cameras"] if c["enabled"]]
            self.assertTrue(main)
            for camera in main:
                self.assertAlmostEqual(camera["orthographic_size"], size, places=3)
        # "Game default" does not move the scale by itself.
        default = self.result("zoom_default")
        self.assertEqual(default["target"], 0)
        self.assertEqual(default["zoom"], start["steps"][-1])

    def test_hud_off_again_draws_nothing(self):
        hud = self.result("hud_off_again")
        self.assertEqual(hud["scale"], 0)
        self.assertEqual([p["shown"] for p in hud["players"]], ["", ""])

    def test_settings_survive_a_restart(self):
        self.assertEqual(self.result("at_boot")[ZOOM]["value"], len(self.result("zoom_start")["steps"]))
        after = self.result("after_restart")
        self.assertEqual(after["hud.coins"]["value"], 1)
        self.assertEqual(after["hud.stamina"]["value"], 0)
        top = self.result("zoom_start")["steps"][-1]
        self.assertEqual(after[ZOOM]["value_text"], f"{top}x")
        zoom = self.result("zoom_after_restart")
        self.assertEqual(zoom["zoom"], top, "the stored zoom was not applied after the restart")
        hud = self.result("hud_after_restart")["players"][0]
        self.assertEqual(hud["shown"], coin_line(hud))

    def test_no_exceptions(self):
        log = self.instance.read_log()
        self.assertNotIn("mod settings: ", "\n".join(line for line in log.splitlines() if "failed" in line))
        self.assertNotIn("NullReferenceException", log)


@unittest.skipUnless(RUN, SKIP_REASON)
class QolCoopHashes(unittest.TestCase):
    """Host with every option on (top zoom, the network overlay Detailed), client with every option
    off; then the client turns its options on and the host turns its off mid-session. Both sides
    have a name from the Mod page's Name entry (docs/port/player-names.md), and each side's pause
    screen showed the names in the pixel font before the hashes are taken. The paired state
    hashes must match."""

    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        cls.relay = LocalRelay.start(name="qol")
        cls.r = {}
        cls.games = {}
        cls.instances = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.games.items()}
            for game in cls.games.values():
                try:
                    game.quit()
                except Exception:
                    pass
            for instance in cls.instances.values():
                instance.wait(30)
            for game in cls.games.values():
                game.close()
            for instance in cls.instances.values():
                instance.kill()
            cls.relay.stop()
            keep_results("qol-coop", cls.r)

    @classmethod
    def _start(cls, name, player):
        # No K2C_PLAYER_NAME: the name comes from the Mod page's entry, as a player sets it.
        instance = mp.launch(name, "")
        cls.instances[name] = instance
        cls.games[name] = instance.client(timeout=150)
        cls.games[name].request("mod_settings", action="set", key=NAME, value=player)
        return cls.games[name]

    @classmethod
    def _set_all(cls, game, on: bool):
        for key in TOGGLES:
            game.request("mod_settings", action="set", key=key, value="on" if on else "off")
        game.request("mod_settings", action="set", key=OVERLAY, value="Detailed" if on else "Off")
        steps = game.request("mod_zoom")["steps"]
        game.request("mod_zoom", action="set", value=f"{steps[-1]}x" if on else "Game default")

    @classmethod
    def _pairs(cls, H, C, count, after_seq=-1):
        mp.wait_until(lambda: len([p for p in mp.pair_samples(H.events, C.events) if p[0]["seq"] > after_seq]) >= count,
                      90, what=f"{count} hash pairs")
        return [p for p in mp.pair_samples(H.events, C.events) if p[0]["seq"] > after_seq]

    @classmethod
    def _scenario(cls):
        r = cls.r
        url = cls.relay.url
        H = cls._start("qol-H", "Hosty")
        C = cls._start("qol-C", "Cleo")
        for game in (H, C):
            game.new_game()
        C.save()
        cls._set_all(H, True)
        cls._set_all(C, False)
        r["host"] = H.host(url)
        r["join"] = C.join(url, r["host"]["code"])
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host Connected")
        # The pause screen's name box on each side, drawn in the menu's pixel font (display only:
        # the hash pairs below are taken after it was drawn).
        for name, game, other in (("box_host", H, "CLEO"), ("box_client", C, "HOSTY")):
            game.request("net_ui", action="open", check=False, timeout=60)
            r[name] = mp.wait_until(lambda: (lambda box: box if box["pixel"] and box["shown_remote"] == other else None)(
                game.request("net_ui", check=False)["user_box"]), 20, what=f"the {name} in the pixel font")
            game.request("net_ui", action="close", check=False, timeout=60)
        H.request("mod_zoom", action="set", value=f"{H.request('mod_zoom')['steps'][-1]}x")
        H.hash_stream(0.5)
        H.request("input", move=1, gallop=True, seconds=5, timeout=30)
        first = cls._pairs(H, C, 8)
        r["pairs_host_on"] = [(h["seq"], h["hash"], c["hash"], mp.differing(h, c)) for h, c in first]
        r["hud_host"] = H.request("mod_hud", action="show_pouch")
        r["hud_client_off"] = C.request("mod_hud")
        r["netinfo_host_on"] = H.request("mod_netinfo")
        r["netinfo_client_off"] = C.request("mod_netinfo")
        r["names"] = (H.net_state()["remote_name"], C.net_state()["remote_name"])
        r["zoom_host"] = H.request("mod_zoom")
        r["zoom_client"] = C.request("mod_zoom")

        # Swap: client on, host off.
        cls._set_all(C, True)
        cls._set_all(H, False)
        C.request("input", move=-1, gallop=True, seconds=5, timeout=30)
        second = cls._pairs(H, C, 8, after_seq=first[-1][0]["seq"])
        r["pairs_swapped"] = [(h["seq"], h["hash"], c["hash"], mp.differing(h, c)) for h, c in second]
        r["hud_client_on"] = C.request("mod_hud", action="show_pouch")
        r["zoom_client_on"] = C.request("mod_zoom")
        r["netinfo_client_on"] = C.request("mod_netinfo")
        r["netinfo_host_off"] = H.request("mod_netinfo")
        H.hash_stream(0)

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def _assert_match(self, key):
        pairs = self.result(key)
        self.assertGreaterEqual(len(pairs), 8)
        for seq, host, client, diff in pairs:
            self.assertEqual(host, client, f"{key}: sample {seq} differs in {diff}")

    def test_hashes_match_with_options_on_at_the_host_only(self):
        self._assert_match("pairs_host_on")
        self.assertTrue(self.result("hud_host")["players"][0]["drawn"])
        self.assertFalse(any(p["drawn"] for p in self.result("hud_client_off")["players"]))
        self.assertNotEqual(self.result("zoom_host")["zoom"], self.result("zoom_client")["zoom"],
                            "both sides had the same zoom; the check would not show a zoom effect")
        on, off = self.result("netinfo_host_on"), self.result("netinfo_client_off")
        self.assertEqual((on["level"], on["shown"]), ("detailed", True), on)
        self.assertEqual((off["level"], off["shown"]), ("off", False), off)
        self.assertEqual(self.result("names"), ("Cleo", "Hosty"))

    def test_the_name_box_uses_the_pixel_font(self):
        menu_font = self.result("hud_host")["font_name"]  # the host's numbers use the Game font: the menu's
        for key, local, remote in (("box_host", "Hosty", "Cleo"), ("box_client", "Cleo", "Hosty")):
            box = self.result(key)
            self.assertEqual((box["local"], box["remote"]), (local, remote), f"{key}: the game's texts changed: {box}")
            self.assertEqual((box["shown_local"], box["shown_remote"]), (local.upper(), remote.upper()), key)
            self.assertTrue(box["pixel"], key)
            self.assertEqual(box["font"], menu_font, f"{key}: not the menu's font")
            self.assertGreaterEqual(box["font_size"], 8, key)
            self.assertEqual(box["missing"], "", f"{key}: letters the pixel font lacks")
            self.assertEqual(box["game_alpha"], 0, f"{key}: the game's smooth text is still drawn")

    def test_hashes_match_with_options_on_at_the_client_only(self):
        self._assert_match("pairs_swapped")
        hud = self.result("hud_client_on")["players"]
        local = [p for p in hud if p.get("local") and p.get("active")]
        self.assertTrue(local, f"the client has no local monarch: {hud}")
        self.assertTrue(any(p["drawn"] for p in hud), f"nothing drawn at the client: {hud}")
        remote = [p for p in hud if p.get("active") and not p.get("local")]
        for player in remote:
            self.assertEqual(player["shown"], "", "the other side's monarch got numbers")
        self.assertEqual(self.result("zoom_client_on")["zoom"], self.result("zoom_client_on")["steps"][-1])
        on, off = self.result("netinfo_client_on"), self.result("netinfo_host_off")
        self.assertEqual((on["level"], on["shown"]), ("detailed", True), on)
        self.assertEqual((off["level"], off["shown"]), ("off", False), off)


if __name__ == "__main__":
    unittest.main()
